"""Reseau cyclable d'une zone : PBF (noeuds avec altitude) -> "traces" continus.

Un trace est une suite d'aretes qui se prolongent de carrefour en carrefour. La
continuite est decidee par l'angle, le type de voie, la reference (D 111) et le
nom ; le nom n'est qu'un indice, jamais une condition. Chaque point garde
l'altitude de SES propres noeuds OSM (jamais celle d'une voie voisine).

Etape independante des seuils de detection (cf detect.py) : son resultat est mis
en cache et reutilise tant que les donnees de la zone ne changent pas.
"""
import math
from collections import defaultdict

import numpy as np
import osmium
from pyproj import Transformer

from slope_map import infer_surface, is_bike_relevant

SKIPPED_SERVICES = {"driveway", "parking_aisle", "drive-through"}
SKIPPED_FOOTWAYS = {"sidewalk", "crossing", "traffic_island", "access_aisle"}
FOOT_HIGHWAYS = {"path", "track", "footway", "pedestrian", "steps", "bridleway"}
STEP_HEIGHT = 0.165  # m, hauteur moyenne d'une marche
BEARING_DIST = 15.0  # distance sur laquelle on mesure la direction d'une voie au carrefour
MAX_TURN = 120.0
MIN_SCORE = -0.5
MIN_RIDEABLE_RUN = 200.0  # m


def _keep(t):
    """Voies utiles a velo ou a pied (course, trail)."""
    highway, bicycle, foot = t.get("highway"), t.get("bicycle"), t.get("foot")
    if not highway or t.get("area") == "yes":
        return False
    bike_ok = is_bike_relevant(highway, bicycle)
    if bike_ok and bicycle in ("yes", "designated", "permissive"):
        return True
    if t.get("service") in SKIPPED_SERVICES:
        return False
    allowed = t.get("access") not in ("private", "no")
    if bike_ok:
        return allowed
    if foot in ("no", "private", "use_sidepath") or t.get("footway") in SKIPPED_FOOTWAYS:
        return False
    return highway in FOOT_HIGHWAYS and (allowed or foot in ("yes", "designated", "permissive"))


def _rideable(t):
    """Voie praticable a velo (VTT compris), d'apres les balises de difficulte OSM.
    Les autres restent dans les donnees : elles servent a pied (course, trail)."""
    highway, bicycle = t.get("highway"), t.get("bicycle")
    if highway == "steps" or bicycle in ("dismount", "no"):
        return False
    if bicycle in ("yes", "designated", "permissive"):
        return True
    if highway in ("footway", "pedestrian", "bridleway"):
        return False
    mtb = t.get("mtb:scale", "")[:1]
    if mtb.isdigit():
        return int(mtb) <= 2
    if t.get("sac_scale", "hiking") not in ("hiking", "strolling"):
        return False
    return t.get("trail_visibility") not in ("bad", "horrible", "no")


def _structure(t):
    return t.get("bridge", "no") != "no" or t.get("tunnel", "no") != "no"


def read_ways(pbf):
    """-> (voies, x, y, z) ; chaque voie porte les index de ses noeuds. Les noeuds
    sans altitude sont ignores."""
    refs, ways = [], []
    for w in osmium.FileProcessor(pbf, osmium.osm.WAY):
        t = w.tags
        if not _keep(t):
            continue
        highway = t.get("highway")
        ways.append({
            "id": w.id, "highway": highway, "name": t.get("name", ""), "ref": t.get("ref", ""),
            "surface": (t.get("surface") or "").strip() or infer_surface(highway, t.get("tracktype", "")),
            "step_count": t.get("step_count", "") if highway == "steps" else "",
            "structure": _structure(t), "rideable": _rideable(t), "ring": t.get("junction") in ("roundabout", "circular"),
        })
        refs.append(np.fromiter((n.ref for n in w.nodes), np.int64))
    if not ways:
        return [], *(np.empty(0) for _ in range(3))
    used = np.unique(np.concatenate(refs))
    lon, lat, z = (np.full(len(used), np.nan) for _ in range(3))
    ids, vals = [], []
    for n in osmium.FileProcessor(pbf, osmium.osm.NODE):
        ele = n.tags.get("ele")
        if ele is None:
            continue
        try:
            vals.append((n.lon, n.lat, float(ele)))
            ids.append(n.id)
        except ValueError:
            pass
    if ids:
        ids, vals = np.array(ids), np.array(vals)
        k = np.minimum(np.searchsorted(used, ids), len(used) - 1)
        ok = used[k] == ids
        lon[k[ok]], lat[k[ok]], z[k[ok]] = vals[ok].T
    x, y = Transformer.from_crs(4326, 2154, always_xy=True).transform(lon, lat)
    out = []
    for w, r in zip(ways, refs):
        idx = np.searchsorted(used, r)
        idx = idx[np.isfinite(z[idx])]
        idx = idx[np.r_[True, np.diff(idx) != 0]] if len(idx) else idx
        if len(idx) > 1:
            w["nodes"] = idx.tolist()
            w["steps_per_m"] = _steps_per_m(w["step_count"], np.hypot(np.diff(x[idx]), np.diff(y[idx])).sum())
            out.append(w)
    return out, np.asarray(x), np.asarray(y), z


def _steps_per_m(count, length):
    """Marches par metre au sol, 0 si le nombre est absent ou invraisemblable (saisie
    fausse, ou marches comptees sur une autre longueur)."""
    if not count.isdigit() or length <= 0:
        return 0.0
    per_m = int(count) / length
    return per_m if 0.5 <= per_m <= 8 else 0.0


def _bearing(nodes, x, y):
    x0, y0 = x[nodes[0]], y[nodes[0]]
    for n in nodes[1:]:
        dx, dy = x[n] - x0, y[n] - y0
        if math.hypot(dx, dy) > BEARING_DIST:
            break
    return math.degrees(math.atan2(dy, dx))


def _score(a, b, turn):
    s = -turn / 45
    if a["ref"] and a["ref"] == b["ref"]:
        s += 2
    if a["name"] and a["name"] == b["name"]:
        s += 2
    if a["highway"].replace("_link", "") == b["highway"].replace("_link", ""):
        s += 1
    return s


def build_strokes(ways, x, y):
    """-> liste de traces ; un trace = [(voie, [noeuds dans le sens du trace]), ...]"""
    x, y = x.tolist(), y.tolist()
    # un rond-point devient un seul carrefour : on le traverse, on n'en fait pas le tour
    hub, members = {}, {}
    for w in ways:
        if w["ring"]:
            group = set(w["nodes"])
            for root in {hub[n] for n in group if n in hub}:  # rond-point en plusieurs voies OSM
                group |= members.pop(root)
            root = min(group)
            members[root] = group
            hub.update(dict.fromkeys(group, root))
    degree = defaultdict(int)
    for w in ways:
        if not w["ring"]:
            last = len(w["nodes"]) - 1
            for k, n in enumerate(w["nodes"]):
                degree[n] += 1 if k in (0, last) else 2
    edges = []
    for wi, w in enumerate(ways):
        if w["ring"]:
            continue
        nodes, start = w["nodes"], 0
        for k in range(1, len(nodes)):
            if k == len(nodes) - 1 or degree[nodes[k]] > 2 or nodes[k] in hub:
                edges.append((wi, nodes[start:k + 1]))
                start = k

    ends = defaultdict(list)
    for i, (_, nodes) in enumerate(edges):
        ends[hub.get(nodes[0], nodes[0])].append((i, 0))
        ends[hub.get(nodes[-1], nodes[-1])].append((i, 1))
    link = {}
    for here in ends.values():
        if len(here) < 2:
            continue
        # simple changement de voie OSM : toujours la meme route (lacet compris). Un chemin a
        # pied qui debouche dans un lacet ne doit pas couper la route : on relie d'abord les
        # deux seules voies cyclables du carrefour.
        rideable = [h for h in here if ways[edges[h[0]][0]]["rideable"]]
        for pair in (here, rideable):
            if len(pair) == 2 and pair[0][0] != pair[1][0]:
                link[pair[0]], link[pair[1]] = pair[1], pair[0]
                here = [h for h in here if h not in pair]
                break
        if len(here) < 2:
            continue
        bearing = [_bearing(edges[i][1] if e == 0 else edges[i][1][::-1], x, y) for i, e in here]
        pairs = []
        for a in range(len(here)):
            for b in range(a + 1, len(here)):
                if here[a][0] == here[b][0]:
                    continue
                turn = 180 - abs((bearing[a] - bearing[b] + 180) % 360 - 180)
                s = _score(ways[edges[here[a][0]][0]], ways[edges[here[b][0]][0]], turn)
                if turn < MAX_TURN and s > MIN_SCORE:
                    pairs.append((-s, edges[here[a][0]][1][0], edges[here[b][0]][1][0], a, b))
        taken = set()
        for *_, a, b in sorted(pairs):
            if a not in taken and b not in taken:
                taken |= {a, b}
                link[here[a]], link[here[b]] = here[b], here[a]

    seen, strokes = set(), []

    def walk(i, end):
        path = []
        while i not in seen:
            seen.add(i)
            wi, nodes = edges[i]
            path.append((wi, nodes if end == 0 else nodes[::-1]))
            following = link.get((i, 1 - end))
            if following is None:
                break
            i, end = following
        strokes.append(path)

    for i in range(len(edges)):
        for end in (0, 1):
            if i not in seen and (i, end) not in link:
                walk(i, end)
    for i in range(len(edges)):  # boucles fermees
        if i not in seen:
            walk(i, 0)
    return strokes


def split_rideable(points, owner, rideable):
    """Coupe un trace la ou il cesse durablement d'etre cyclable (route prolongee par un
    sentier de randonnee) : la partie roulante reste ainsi une cote a part entiere. Un
    passage plus court que MIN_RIDEABLE_RUN ne coupe pas."""
    step = np.hypot(*np.diff(points[:, :2], axis=0).T)
    ok = rideable[owner[1:]]  # par segment : la voie de son point d'arrivee
    edges = np.flatnonzero(np.diff(ok)) + 1
    runs = [[a, b, bool(ok[a])] for a, b in zip(np.r_[0, edges], np.r_[edges, len(ok)])]
    while len(runs) > 1:
        lengths = [step[a:b].sum() for a, b, _ in runs]
        k = int(np.argmin(lengths))
        if lengths[k] >= MIN_RIDEABLE_RUN:
            break
        lo, hi = max(k - 1, 0), min(k + 1, len(runs) - 1)  # absorbe par ses voisins
        runs[lo:hi + 1] = [[runs[lo][0], runs[hi][1], not runs[k][2]]]
    return [(points[a:b + 1], owner[a:b + 1]) for a, b, _ in runs]


def load_network(pbf):
    """Reseau pret pour detect.py : par trace, coordonnees, altitude et voie de chaque point."""
    ways, x, y, z = read_ways(pbf)
    strokes = []
    rideable = np.array([w["rideable"] for w in ways], bool)
    for path in build_strokes(ways, x, y):
        nodes, owner = [], []
        for wi, ns in path:
            ns = ns[1:] if nodes and nodes[-1] == ns[0] else ns
            nodes += ns
            owner += [wi] * len(ns)
        stairs = any(ways[wi]["highway"] == "steps" for wi, _ in path)
        if len(nodes) < 2 or (np.ptp(z[nodes]) < 5 and not stairs):
            continue  # plat de bout en bout : aucune cote possible, inutile de le stocker
        points = np.column_stack([x[nodes], y[nodes], z[nodes]])
        strokes += split_rideable(points, np.array(owner, np.int32), rideable)
    keep = ("highway", "name", "ref", "surface", "structure", "rideable", "steps_per_m")
    return {"ways": [tuple(w[k] for k in keep) for w in ways], "strokes": strokes}
