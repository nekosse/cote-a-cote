#!/usr/bin/env python3
"""Calcul des cotes, zone par zone, en ne refaisant que ce qui a change.

  build.py <highways.pbf> <dossier_sortie> [--zones 5,45 0,47] [--workers 4]

Trois etapes, chacune sautee si ses entrees n'ont pas bouge :
  1. decoupage du PBF en zones de 1 degre + marge (seulement si le PBF a change)
  2. reseau d'une zone (si les donnees OSM de la zone, ou network.py, ont change)
  3. cotes d'une zone (si son reseau, ou detect.py, a change)

Changer un seuil dans detect.py ne relance donc que l'etape 3 ; un nouvel export
OSM ne relance que les zones dont le contenu differe. La marge evite de couper
les cotes au bord : chaque cote appartient a la zone ou se trouve son pied.
"""
import argparse
import hashlib
import json
import multiprocessing
import os
import pickle
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from detect import find_climbs, to_features  # noqa: E402
from network import load_network  # noqa: E402

MARGIN = 0.15  # degres, ~11-16 km
LON, LAT = range(-6, 10), range(41, 52)


def digest(*parts):
    h = hashlib.sha256()
    for part in parts:
        if os.path.exists(part):
            with open(part, "rb") as f:
                while block := f.read(1 << 20):
                    h.update(block)
        else:
            h.update(part.encode())
    return h.hexdigest()[:20]


CODE = {
    "network": digest(os.path.join(HERE, "network.py"), os.path.join(HERE, "slope_map.py")),
    "detect": digest(os.path.join(HERE, "detect.py"), os.path.join(HERE, "slope_map.py")),
}


def zone_name(lon, lat):
    return f"lon{lon:+03d}_lat{lat:+03d}"


def write_atomic(path, data):
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)


def read_json(path):
    return json.load(open(path)) if os.path.exists(path) else {}


def osmium_extract(source, target, west, south, east, north):
    """Voies completes ayant au moins un noeud dans l'emprise."""
    subprocess.run(["osmium", "extract", "--no-progress", "--overwrite", "-b", f"{west},{south},{east},{north}",
                    source, "-o", target + ".tmp.pbf"], check=True)
    os.replace(target + ".tmp.pbf", target)


def extract(pbf, zones, cache):
    """Decoupe les zones manquantes ou perimees (PBF different).

    Une seule extraction a la fois : osmium prend ~4 Go quelle que soit la zone (index par
    identifiant de noeud). Pour ne pas relire toute la France a chaque zone, on decoupe
    d'abord une bande nord-sud, puis ses zones."""
    stat = os.stat(pbf)
    source = f"{os.path.abspath(pbf)}:{stat.st_size}:{stat.st_mtime_ns}:{MARGIN}"
    state_path = os.path.join(cache, "extracts.json")
    state = read_json(state_path)
    path = lambda z: os.path.join(cache, zone_name(*z) + ".pbf")  # noqa: E731
    todo = [z for z in zones if state.get(zone_name(*z)) != source or not os.path.exists(path(z))]
    band = os.path.join(cache, "band.pbf")
    for lon in sorted({z[0] for z in todo}):
        column, t0 = [z for z in todo if z[0] == lon], time.time()
        west, east, origin = lon - MARGIN, lon + 1 + MARGIN, pbf
        if len(column) > 1:
            osmium_extract(pbf, band, west, min(z[1] for z in column) - MARGIN,
                           east, max(z[1] for z in column) + 1 + MARGIN)
            origin = band
        for z in column:
            osmium_extract(origin, path(z), west, z[1] - MARGIN, east, z[1] + 1 + MARGIN)
            state[zone_name(*z)] = source
        write_atomic(state_path, json.dumps(state, indent=1).encode())
        print(f"decoupage : bande {lon:+d}, {len(column)} zones en {time.time() - t0:.0f}s", flush=True)
    if os.path.exists(band):
        os.remove(band)


def process(zone, cache, out, previous):
    t0, name = time.time(), zone_name(*zone)
    pbf, net_path = (os.path.join(cache, name + ext) for ext in (".pbf", ".network.pickle"))
    out_path = os.path.join(out, f"climbs_{name}.geojson")
    net_key = digest(digest(pbf), CODE["network"])
    climb_key = digest(net_key, CODE["detect"])
    if previous.get("climbs") == climb_key and os.path.exists(out_path):
        return name, previous, "inchangee", time.time() - t0
    if previous.get("network") == net_key and os.path.exists(net_path):
        with open(net_path, "rb") as f:
            network = pickle.load(f)
        what = "cotes"
    else:
        network = load_network(pbf)
        write_atomic(net_path, pickle.dumps(network, protocol=5))
        what = "reseau + cotes"
    lon, lat = zone
    features = to_features(find_climbs(network), (lon, lat, lon + 1, lat + 1))
    write_atomic(out_path, json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False).encode())
    return name, {"network": net_key, "climbs": climb_key, "n": len(features)}, what, time.time() - t0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pbf")
    ap.add_argument("out")
    ap.add_argument("--zones", nargs="+", help="lon,lat du coin sud-ouest (defaut : toute la France)")
    ap.add_argument("--workers", type=int, default=4)
    argv = sys.argv[1:]
    args = ap.parse_args([" " + a if a[:1] == "-" and a[1:2].isdigit() else a for a in argv])  # "-2,44"
    zones = [tuple(map(int, z.split(","))) for z in args.zones] if args.zones else [(a, b) for a in LON for b in LAT]
    cache = os.path.join(args.out, "_cache")
    os.makedirs(cache, exist_ok=True)
    t0 = time.time()
    extract(args.pbf, zones, cache)

    manifest_path = os.path.join(cache, "manifest.json")
    manifest = read_json(manifest_path)
    zones.sort(key=lambda z: -os.path.getsize(os.path.join(cache, zone_name(*z) + ".pbf")))
    failed = 0
    with ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        jobs = {pool.submit(process, z, cache, args.out, manifest.get(zone_name(*z), {})): z for z in zones}
        for i, job in enumerate(as_completed(jobs), 1):
            try:
                name, entry, what, dt = job.result()
            except Exception as e:  # une zone en echec ne bloque pas les autres ; elle sera refaite
                failed += 1
                print(f"[{i}/{len(zones)}] {zone_name(*jobs[job])}: ERREUR {e!r}", flush=True)
                continue
            manifest[name] = entry
            write_atomic(manifest_path, json.dumps(manifest, indent=1).encode())
            print(f"[{i}/{len(zones)}] {name}: {entry['n']} cotes ({what}, {dt:.1f}s)", flush=True)
    total = sum(manifest.get(zone_name(*z), {}).get("n", 0) for z in zones)
    print(f"termine : {total} cotes, {failed} erreur(s), {time.time() - t0:.0f}s")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
