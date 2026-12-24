"""Pages statiques pour les moteurs de recherche et les IA : cols, guides, classement.

    python3 pipeline/build_pages.py [--out firebase_deploy/public]

Lit les cotes calculees (frontend/by_tile_v2), les cols nommes d'OpenStreetMap et les textes de
pages/. Reecrit entierement cols/, guides/, classement/ et confidentialite/ dans le dossier de sortie.
Un col n'a de page que si le rapprochement est sur : voir sure().
"""
import argparse, collections, datetime, glob, html, json, math, os, re, shutil, subprocess, sys, unicodedata, urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "frontend/by_tile_v2/_cache")
# premier lot, a relire avant d'elargir
COLS = ["Col du Tourmalet", "Col d'Izoard", "Col de l'Iseran", "Col d'Aspin", "Col d'Allos",
        "Col de Porte", "Col du Granier", "Col du Soulor", "Col du Lautaret", "Col du Télégraphe"]
GUIDES = ["preparer-course-montagne-en-plaine", "fractionne-en-cote", "preparer-un-col-a-velo-sans-montagne"]
SOURCES = {
    "minetti": ("Minetti et al., 2002, Journal of Applied Physiology : coût énergétique de la marche et de la course en forte pente", "10.1152/japplphysiol.01177.2001"),
    "barnes": ("Barnes et al., 2013, International Journal of Sports Physiology and Performance : intervalles en côte et performance", "10.1123/ijspp.8.6.639"),
    "bontemps": ("Bontemps et al., 2020, Sports Medicine : effets de la course en descente, revue des études", "10.1007/s40279-020-01355-z"),
}
RAMP = [(0, 246, 211, 190), (5, 240, 163, 122), (8, 222, 92, 66), (12, 170, 36, 66), (20, 84, 28, 78)]
esc = html.escape


def num(v, d=0):
    return f"{v:,.{d}f}".replace(",", " ").replace(".", ",")


def low(name):
    return name[0].lower() + name[1:] if name.startswith(("Col ", "Pas ")) else name


def dist(m):
    return num(m / 1000, 1) + " km" if m >= 1000 else num(m) + " m"


def slug(s):
    s = unicodedata.normalize("NFD", s.lower().replace("œ", "oe"))
    return re.sub(r"[^a-z0-9]+", "-", "".join(c for c in s if not unicodedata.combining(c))).strip("-")


def tone(g):
    g = max(0, min(20, g))
    i = next(k for k in range(len(RAMP) - 1) if g <= RAMP[k + 1][0])
    a, b = RAMP[i], RAMP[i + 1]
    u = (g - a[0]) / (b[0] - a[0])
    return "rgb(" + ",".join(str(round(a[k] + (b[k] - a[k]) * u)) for k in (1, 2, 3)) + ")"


# --- donnees ---
def load_climbs():
    out = []
    for f in sorted(glob.glob(os.path.join(ROOT, "frontend/by_tile_v2/climbs_*.geojson"))):
        with open(f) as fh:
            for x in json.load(fh)["features"]:
                p = x["properties"]
                if p["elev_gain_m"] < 50:
                    continue
                g = x["geometry"]
                line = g["coordinates"] if g["type"] == "LineString" else [q for l in g["coordinates"] for q in l]
                p["mid"] = line[len(line) // 2]
                p["ele"] = [float(v) for v in p["profile"].split(",") if v] if p.get("profile") else []
                p["B"], p["T"] = ([float(v) for v in p[k].split(",")] for k in ("bot", "top"))
                p["named"] = not p["name"].endswith("sans nom")
                out.append(p)
    return out


def load_cols():
    """Cols nommes d'OpenStreetMap, extraits une fois de l'export."""
    path = os.path.join(CACHE, "cols.opl")
    if not os.path.exists(path):
        subprocess.run(["osmium", "tags-filter", "--no-progress", "-R", "-f", "opl", "-o", path,
                        os.path.join(ROOT, "_work_pbf/highways_france.pbf"), "n/mountain_pass=yes"], check=True)
    dec = lambda s: re.sub(r"%([0-9a-f]+)%", lambda m: chr(int(m[1], 16)), s)
    out = []
    for l in open(path):
        m = re.search(r" T(\S*) x(\S+) y(\S+)", l)
        t = dict(dec(kv).split("=", 1) for kv in m[1].split(",") if "=" in kv) if m else {}
        if "name" in t and re.match(r"^[\d.]+$", t.get("ele", "")):
            out.append((t["name"], float(m[2]), float(m[3]), float(t["ele"])))
    return out


def metres(a, b):
    return math.hypot((a[0] - b[0]) * math.cos(math.radians(a[1])), a[1] - b[1]) * 111320


def sure(p, col):
    """La montee finit bien a ce col : sommet a moins de 80 m et 15 m d'altitude pres, voie nommee."""
    return p["bike"] and p["named"] and p["ele"] and metres(p["T"], col[1:3]) <= 80 and abs(p["ele"][-1] - col[3]) <= 15


def communes(points):
    path = os.path.join(CACHE, "communes.json")
    known = json.load(open(path)) if os.path.exists(path) else {}
    key = lambda q: f"{q[0]:.5f},{q[1]:.5f}"
    def one(k):
        lng, lat = k.split(",")
        r = json.load(urllib.request.urlopen(f"https://geo.api.gouv.fr/communes?lat={lat}&lon={lng}&fields=nom,departement&format=json", timeout=20))
        return [r[0]["nom"], r[0]["departement"]["nom"]] if r else None
    todo = sorted({key(q) for q in points} - set(known))
    with ThreadPoolExecutor(6) as ex:
        known.update(zip(todo, ex.map(one, todo)))
    json.dump(known, open(path, "w"), ensure_ascii=False)
    return lambda q: known[key(q)]


def paved(p):
    """Au moins 80 % de bitume renseigne dans OSM (le "~" marque un revetement suppose)."""
    ok = 0
    for part in (p.get("surface") or "").split(","):
        k, _, v = part.rpartition(":")
        if k in ("asphalt", "paved", "concrete", "concrete:plates"):
            ok += float(v or 0)
    return ok >= 80


# --- mise en page ---
def link(p):
    return f"/#c={p['mid'][1]:.5f},{p['mid'][0]:.5f},{p['length_m']},{p['elev_gain_m']},{urllib.parse.quote(p['name'], safe='')}&bm=plan"


def km_grades(p):
    """Pente de chaque kilometre, puis du reste s'il depasse 200 m."""
    n, L, e = len(p["ele"]) - 1, p["length_m"], p["ele"]
    def at(d):
        t = min(n - 1e-9, d / L * n); i = int(t)
        return e[i] + (e[i + 1] - e[i]) * (t - i)
    out, d = [], 0
    while d < L - 200:
        b = min(L, d + 1000)
        out.append((d, b, at(d), at(b), (at(b) - at(d)) / (b - d) * 100))
        d = b
    return out


def profile_svg(p, label):
    W, H, base, top = 760, 250, 214, 26
    e, n, L = p["ele"], len(p["ele"]) - 1, p["length_m"]
    lo, hi = min(e), max(e)
    X = lambda d: d / L * W
    Y = lambda v: base - 24 - (v - lo) / (hi - lo or 1) * (base - 24 - top)
    pts = [(X(i / n * L), Y(v)) for i, v in enumerate(e)]
    out = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{esc(label)}">']
    for a, b, ea, eb, g in km_grades(p):
        inner = [q for q in pts if X(a) < q[0] < X(b)]
        poly = [(X(a), base), (X(a), Y(ea)), *inner, (X(b), Y(eb)), (X(b), base)]
        out.append('<polygon points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in poly) + f'" fill="{tone(g)}" stroke="#fff" stroke-width="1"/>')
        if X(b) - X(a) > 27:
            out.append(f'<text x="{(X(a) + X(b)) / 2:.1f}" y="{base - 7}" text-anchor="middle" font-size="{14 if L < 14000 else 12}" font-weight="600" fill="{"#fff" if g >= 7 else "#16221d"}">{num(g)}</text>')
    out.append('<polyline points="' + " ".join(f"{x:.1f},{y:.1f}" for x, y in pts) + '" fill="none" stroke="#16221d" stroke-width="2.5" stroke-linejoin="round"/>')
    step = 5000 if L > 9000 else 2000 if L > 4000 else 1000
    for d in range(0, int(L), step):
        out.append(f'<text x="{X(d) + (0 if d == 0 else -4):.1f}" y="{H - 14}" font-size="14" fill="#4f5c55">{"Départ" if d == 0 else str(d // 1000) + " km"}</text>')
    out.append(f'<text x="{W}" y="16" text-anchor="end" font-size="15" font-weight="600" fill="#16221d">{num(e[-1])} m</text>')
    out.append(f'<text x="0" y="{Y(e[0]) - 10:.1f}" font-size="15" font-weight="600" fill="#16221d">{num(e[0])} m</text></svg>')
    return "".join(out)


class Site:
    def __init__(self, out):
        self.out, self.urls = out, []
        self.conf = json.load(open(os.path.join(ROOT, "pages/config.json")))
        self.date = datetime.date.today().isoformat()
        if self.conf["ga_id"] and not self.conf["contact"]:
            sys.exit("pages/config.json : un contact est obligatoire pour activer la mesure d'audience")

    def write(self, path, text):
        full = os.path.join(self.out, path)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        with open(full, "w") as fh:
            fh.write(text)

    def page(self, path, title, desc, body, crumbs=(), data=(), image="apercu.png", index=True):
        site, url = self.conf["site"], self.conf["site"] + "/" + path
        trail = [("Accueil", "/"), *crumbs]
        ld = [*data, {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": i + 1, "name": n, "item": site + u} for i, (n, u) in enumerate([*trail, (title, "/" + path)])]}]
        nav = '<a href="/">Carte</a><a href="/cols/">Cols</a><a href="/guides/">Guides</a><a href="/classement/">Classement</a>'
        doc = f"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} | Côte à côte</title>
<meta name="description" content="{esc(desc)}">
<link rel="canonical" href="{url}">
{'' if index else '<meta name="robots" content="noindex">'}
<meta property="og:type" content="article">
<meta property="og:site_name" content="Côte à côte">
<meta property="og:locale" content="fr_FR">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:url" content="{url}">
<meta property="og:image" content="{site}/{image}">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#17473a">
<link rel="stylesheet" href="https://unpkg.com/@fontsource/barlow@5.0.13/latin-500.css">
<link rel="stylesheet" href="https://unpkg.com/@fontsource/barlow@5.0.13/latin-600.css">
<link rel="stylesheet" href="https://unpkg.com/@fontsource/barlow-condensed@5.0.13/latin-700.css">
<link rel="stylesheet" href="/style.css">
{"".join('<script type="application/ld+json">' + json.dumps(d, ensure_ascii=False).replace("<", chr(92) + "u003c") + "</script>" for d in ld)}
</head>
<body>
<header><div class="wrap"><a class="logo" href="/">Côte à côte</a>{nav}</div></header>
<main class="wrap">
<nav class="crumbs" aria-label="Fil d'Ariane">{" / ".join(f'<a href="{u}">{esc(n)}</a>' for n, u in trail)}</nav>
<h1>{esc(title)}</h1>
{body}
</main>
<footer><div class="wrap"><nav>{nav}<a href="/confidentialite/">Confidentialité et sources</a><a href="#" data-mesure>Mesure d'audience</a></nav>
<p>Données © les contributeurs d'<a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>. Calculs Côte à côte.</p></div></footer>
<script src="/site.js" defer></script>
</body>
</html>
"""
        self.write(path + "index.html" if path.endswith("/") else path, re.sub(r"\n\n+", "\n", doc))
        if index:
            self.urls.append(url)


def article(site, title, desc, path):
    return {"@context": "https://schema.org", "@type": "Article", "headline": title, "description": desc, "inLanguage": "fr",
            "url": f"{site.conf['site']}/{path}", "image": f"{site.conf['site']}/apercu.png", "dateModified": site.date,
            "author": {"@type": "Organization", "name": "Côte à côte", "url": site.conf["site"]}}


def ville_form(query, label):
    return (f'<form class="tool" data-find="{esc(query)}"><label for="ville">Ta ville</label><div class="line">'
            f'<input id="ville" name="ville" autocomplete="address-level2" placeholder="Tours, Lille, Nantes" required><button class="btn">{esc(label)}</button></div>'
            '<span class="muted">La carte s\'ouvre avec les côtes les plus adaptées autour de chez toi.</span></form>')


def calc_form(goal, hill):
    return (f'<form class="tool" id="calc"><div class="line"><label style="flex:1 1 200px">Dénivelé voulu, en mètres<input name="goal" type="number" min="1" inputmode="numeric" value="{goal}" style="width:100%"></label>'
            f'<label style="flex:1 1 200px">Dénivelé de ta côte, en mètres<input name="hill" type="number" min="1" inputmode="numeric" value="{hill}" style="width:100%"></label></div>'
            f'<output>{math.ceil(goal / hill)} montées</output></form>')


def climb_time(L, grade, watts, mass=80):
    """Duree (min) a puissance constante : gravite, roulement (0,004), air (SCx 0,32), 3 % de pertes."""
    s = math.sin(math.atan(grade / 100)); lo, hi = 0.1, 25
    for _ in range(60):
        v = (lo + hi) / 2
        need = (mass * 9.81 * (s + 0.004) + 0.5 * 1.1 * 0.32 * v * v) * v
        lo, hi = (v, hi) if need < watts * 0.97 else (lo, v)
    return L / lo / 60


def hhmm(m):
    m = round(m)
    return f"{m // 60} h {m % 60:02d}" if m >= 60 else f"{m} min"


# --- pages ---
def build_cols(site, climbs, cols, where):
    groups = collections.OrderedDict((c, []) for c in COLS)
    ele = {}
    for c in cols:
        if c[0] not in groups:
            continue
        for p in climbs:
            if p["elev_gain_m"] >= 300 and abs(p["T"][1] - c[2]) < 0.002 and sure(p, c) and where(p["B"]):
                groups[c[0]].append(p); ele[c[0]] = c[3]
    times = []
    for name, ps in groups.items():
        if not ps:
            sys.exit(f"{name} : aucune montee sure")
        ps.sort(key=lambda p: -p["elev_gain_m"])
        path, title = f"cols/{slug(name)}/", f"{name} à vélo : profil et pente"
        body, facts = [], []
        for p in ps:
            town, dep = where(p["B"])
            grades = km_grades(p); full = [g for g in grades if g[1] - g[0] >= 999]
            hard = max(full or grades, key=lambda g: g[4])
            fact = f"Depuis {town} ({dep}), le {low(name)} se grimpe sur {dist(p['length_m'])} avec {num(p['elev_gain_m'])} m de dénivelé positif, à {num(p['avg_grade'], 1)} % de moyenne."
            facts.append(fact)
            surf = "Route goudronnée" if paved(p) else "Route sans doute goudronnée, à confirmer"
            others = "".join(f"<tr><td>{num(a / 1000, 1)} à {num(b / 1000, 1)} km</td><td class='num'>{num(ea)} m</td><td class='num'>{num(eb)} m</td><td class='num'>{num(g, 1)} %</td></tr>" for a, b, ea, eb, g in grades)
            body.append(f"""<h2>Depuis {esc(town)}</h2>
<p>{esc(fact) if p is not ps[0] else ""} La montée passe de {num(p['ele'][0])} à {num(p['ele'][-1])} m d'altitude. Le kilomètre le plus dur, entre {num(hard[0] / 1000)} et {num(hard[1] / 1000)} km, est à {num(hard[4], 1)} %.</p>
<dl class="stats"><div><dt>longueur</dt><dd>{dist(p['length_m'])}</dd></div><div><dt>dénivelé</dt><dd>+{num(p['elev_gain_m'])} m</dd></div><div><dt>pente moyenne</dt><dd>{num(p['avg_grade'], 1)} %</dd></div><div><dt>km le plus dur</dt><dd>{num(hard[4], 1)} %</dd></div></dl>
<figure>{profile_svg(p, f"Profil du {low(name)} depuis {town} : {dist(p['length_m'])}, de {num(p['ele'][0])} à {num(p['ele'][-1])} mètres")}<figcaption>Pente moyenne de chaque kilomètre, en %. {surf}, {esc(p['name'])}.</figcaption></figure>
<p><a class="btn" href="{esc(link(p))}">Voir sur la carte et créer un GPX</a></p>
<details><summary>Pente kilomètre par kilomètre</summary><div class="scroll"><table><tr><th>Portion</th><th class="num">Départ</th><th class="num">Arrivée</th><th class="num">Pente</th></tr>{others}</table></div></details>""")
            times.append((name, town, p))
        lead = f"Le {low(name)} culmine à {num(ele[name])} m. " + facts[0]
        if len(ps) > 1:
            lead += f" {'Un autre versant est décrit' if len(ps) == 2 else str(len(ps) - 1) + ' autres versants sont décrits'} plus bas."
        near = [c for c in groups if c != name]
        body.append(f"""<h2>D'où viennent ces chiffres</h2>
<p>Le tracé vient d'OpenStreetMap et l'altitude est lissée. La montée commence là où la pente devient continue : le départ peut donc différer de celui des panneaux ou d'autres sites. Compte quelques dizaines de mètres d'écart sur le dénivelé.</p>
<p>Avant de partir, vérifie l'ouverture de la route : les cols d'altitude ferment en hiver. Pour t'y préparer, lis <a href="/guides/preparer-un-col-a-velo-sans-montagne/">comment préparer un grand col sans montagne à côté</a>.</p>
<h2>Autres cols</h2><p>{", ".join(f'<a href="/cols/{slug(c)}/">{esc(c)}</a>' for c in near)}</p>""")
        desc = facts[0]
        site.page(path, title, desc[:1].upper() + desc[1:], f'<p class="lead">{esc(lead)}</p>' + "\n".join(body), [("Cols", "/cols/")], [article(site, title, desc, path)], image=f"cols/{slug(name)}/apercu.png")
        preview(os.path.join(site.out, path, "apercu.png"), name, f"{dist(ps[0]['length_m'])}   +{num(ps[0]['elev_gain_m'])} m   {num(ps[0]['avg_grade'], 1)} %", ps[0])
    items = "".join(f'<li><a href="/cols/{slug(c)}/">{esc(c)}</a><span>{num(ele[c])} m, {esc("; ".join("depuis " + where(p["B"])[0] + " " + dist(p["length_m"]) + " à " + num(p["avg_grade"], 1) + " %" for p in ps))}</span></li>' for c, ps in groups.items())
    site.page("cols/", "Les grands cols de France à vélo", "Profil, longueur, dénivelé et pente kilomètre par kilomètre des grands cols français, versant par versant.",
              f'<p class="lead">Le profil de chaque versant, avec la pente kilomètre par kilomètre. Pour les autres montées, <a href="/">cherche sur la carte</a>.</p><ul class="links">{items}</ul>')
    return times


def build_guides(site, times):
    rows = []
    for name in ("Col du Tourmalet", "Col d'Izoard", "Col du Télégraphe"):
        n, town, p = next(t for t in times if t[0] == name)
        rows.append(f'<tr><td><a href="/cols/{slug(n)}/">{esc(n)}</a> depuis {esc(town)}</td><td class="num">{dist(p["length_m"])} à {num(p["avg_grade"], 1)} %</td>' +
                    "".join(f'<td class="num">{hhmm(climb_time(p["length_m"], p["avg_grade"], w))}</td>' for w in (150, 200, 250)) + "</tr>")
    temps = '<div class="scroll"><table><tr><th>Montée</th><th class="num">Profil</th><th class="num">150 W</th><th class="num">200 W</th><th class="num">250 W</th></tr>' + "".join(rows) + "</table></div>"
    done = []
    for g in GUIDES:
        head, body = open(os.path.join(ROOT, "pages/guides", g + ".html")).read().split("---\n", 1)
        meta = dict(l.split(":", 1) for l in head.strip().splitlines())
        title, desc = meta["titre"].strip(), meta["resume"].strip()
        body = body.replace("{{temps}}", temps)
        body = re.sub(r"\{\{calcul:(\d+):(\d+)\}\}", lambda m: calc_form(int(m[1]), int(m[2])), body)
        body = re.sub(r"\{\{ville:([^:}]+):([^}]+)\}\}", lambda m: ville_form(m[1], m[2]), body)
        assert "{{" not in body, g
        src = meta.get("sources", "").split()
        if src:
            body += "<h2>Sources</h2><ul>" + "".join(f'<li><a href="https://doi.org/{SOURCES[s][1]}">{esc(SOURCES[s][0])}</a></li>' for s in src) + "</ul>"
        done.append((g, title, desc, body))
    for g, title, desc, body in done:
        body += '<h2>À lire aussi</h2><ul class="links">' + "".join(f'<li><a href="/guides/{o[0]}/">{esc(o[1])}</a></li>' for o in done if o[0] != g) + "</ul>"
        site.page(f"guides/{g}/", title, desc, body, [("Guides", "/guides/")], [article(site, title, desc, f"guides/{g}/")])
    site.page("guides/", "Guides d'entraînement en côte", "S'entraîner en côte à pied ou à vélo, même en plaine : séances, choix de la côte et préparation d'un objectif.",
              '<p class="lead">S\'entraîner au dénivelé avec les côtes que tu as autour de toi, même si elles sont petites.</p><ul class="links">' +
              "".join(f'<li><a href="/guides/{g}/">{esc(t)}</a><span>{esc(d)}</span></li>' for g, t, d, _ in done) + "</ul>")


def build_ranking(site, climbs, cols, where_all):
    road = [p for p in climbs if p["bike"] and p["named"] and paved(p)]
    picks = {
        "gain": sorted(road, key=lambda p: -p["elev_gain_m"])[:70],
        "long": sorted(road, key=lambda p: -p["length_m"])[:70],
        "raide": sorted((p for p in road if p["length_m"] >= 1000), key=lambda p: -p["avg_grade"])[:90],
        "marches": sorted((p for p in climbs if p.get("steps") and p["named"]), key=lambda p: -p["steps"])[:60],
    }
    where = where_all([q for l in picks.values() for p in l for q in (p["B"], p["T"])])
    def label(p):
        """Nom de la voie, precise par le col ou la commune d'arrivee."""
        a, b = where(p["B"]), where(p["T"])
        col = next((c[0] for c in cols if abs(p["T"][1] - c[2]) < 0.002 and sure(p, c)), None)
        if col and slug(col) not in slug(p["name"]):
            return f"{p['name']}, {low(col)}"
        return p["name"] if col or a[0] == b[0] or not re.match(r"[A-Z] ?\d", p["name"]) else f"{p['name']}, vers {b[0]}"
    def rows(key, n):
        out, kept = [], []
        for p in picks[key]:
            a, b = where(p["B"]), where(p["T"])
            # hors de France, ou deux variantes de la meme montee : on garde la premiere
            if not a or not b or any(metres(p["T"], k["T"]) < 300 and metres(p["B"], k["B"]) < 3000 for k in kept):
                continue
            kept.append(p)
            last = f'{num(p["steps"])} marches' if key == "marches" else f'{num(p["avg_grade"], 1)} %'
            out.append(f'<tr><td class="num">{len(kept)}</td><td><a href="{esc(link(p))}">{esc(label(p) if key in ("gain", "long") else p["name"])}</a><br><span class="muted">{esc(a[0])}, {esc(a[1])}</span></td><td class="num">{dist(p["length_m"])}</td><td class="num">+{num(p["elev_gain_m"])} m</td><td class="num">{last}</td></tr>')
            if len(kept) == n:
                break
        assert len(kept) == n, (key, len(kept))
        return '<div class="scroll"><table><tr><th class="num">N°</th><th>Montée</th><th class="num">Longueur</th><th class="num">D+</th><th class="num">' + ("Marches" if key == "marches" else "Pente") + "</th></tr>" + "".join(out) + "</table></div>", kept[0]
    gain, g1 = rows("gain", 15); lng, l1 = rows("long", 15); steep, _ = rows("raide", 10); stairs, s1 = rows("marches", 10)
    lead = (f"Parmi les montées goudronnées sans interruption marquée, celle du Mont Ventoux arrive en tête : +{num(g1['elev_gain_m'])} m en {dist(g1['length_m'])} depuis {where(g1['B'])[0]}. "
            f"La plus longue est la {l1['name']} en {where(l1['B'])[1]}, avec {dist(l1['length_m'])}.")
    assert "Ventoux" in g1["name"] and l1["name"] == "D 84", "relire la phrase d'introduction du classement"
    body = f"""<p class="lead">{esc(lead)}</p>
<p>Classement calculé sur un peu plus d'un million de côtes. Une ascension coupée par un long replat ou une descente y compte en plusieurs montées, ce qui écarte certains grands cols. <a href="#limites">Voir les limites</a>.</p>
<h2>Les plus grands dénivelés</h2>{gain}
<h2>Les plus longues</h2>{lng}
<h2>Les plus raides sur au moins 1 km</h2><p>Pente moyenne du bas au sommet, sur des voies au bitume confirmé dans OpenStreetMap. Certaines sont étroites ou réservées aux riverains : renseigne-toi avant d'y aller.</p>{steep}
<h2>Les plus grands escaliers</h2><p>Seulement les escaliers nommés dont le nombre de marches est renseigné dans OpenStreetMap.</p>{stairs}
<h2 id="limites">Ce que ce classement ne dit pas</h2>
<p>Une montée s'arrête quand la route redescend nettement. Un même col peut donc apparaître en plusieurs morceaux, ou commencer plus haut que sur les panneaux. L'altitude vient d'OpenStreetMap et reste approximative, surtout sur les pentes courtes. Une erreur ? Elle se corrige directement sur <a href="https://www.openstreetmap.org">OpenStreetMap</a>.</p>"""
    title = "Les plus grandes côtes de France"
    site.page("classement/", title, lead, body, data=[article(site, title, lead, "classement/")])


def build_privacy(site):
    ga, contact = site.conf["ga_id"], site.conf["contact"]
    who = f'<p>Pour toute question ou demande sur tes données : <a href="mailto:{esc(contact)}">{esc(contact)}</a>.</p>' if contact else ""
    audience = """<h2>Mesure d'audience</h2>
<p>Avec ton accord seulement, le site utilise Google Analytics pour compter les visites et savoir quelles pages servent. Sans accord, rien n'est chargé et aucun cookie n'est posé.</p>
<ul><li><b>Ce qui est mesuré :</b> pages vues, type d'appareil, pays et ville approximatifs, site ou lien d'où tu viens, et l'usage de quelques boutons, comme le téléchargement d'un GPX.</li>
<li><b>Ce qui ne part pas :</b> ta position, ton domicile, la ville cherchée et la côte ouverte.</li>
<li><b>Destinataire :</b> Google, qui peut traiter ces données hors de l'Union européenne. La publicité est désactivée.</li>
<li><b>Durée :</b> les cookies expirent au bout de 13 mois au plus, et ton choix t'est redemandé après 6 mois.</li></ul>
<p>Tu peux changer d'avis à tout moment : <a href="#" data-mesure>modifier mon choix</a>.</p>
<p>Tu peux demander l'accès à tes données ou leur effacement, et saisir la <a href="https://www.cnil.fr">CNIL</a> en cas de problème.</p>""" if ga else """<h2>Mesure d'audience</h2><p>Le site ne mesure pas son audience et ne pose aucun cookie.</p>"""
    body = f"""<p class="lead">Le site n'a ni compte ni publicité. Ta position et ton domicile restent dans ton navigateur, sauf quand tu demandes un itinéraire ou une boucle.</p>
{audience}
<h2>Services utilisés</h2>
<p>Pour fonctionner, la page appelle ces services, qui voient ton adresse IP comme tout site web :</p>
<ul><li><b>Firebase Hosting (Google)</b> héberge le site.</li>
<li><b>unpkg</b> fournit les polices et la bibliothèque de carte.</li>
<li><b>OpenFreeMap, Amazon Web Services et l'IGN</b> fournissent le fond de carte, le relief et les photos aériennes.</li>
<li><b>IGN</b> reçoit le texte que tu tapes dans la recherche de lieu.</li>
<li><b>BRouter</b> reçoit ton point de départ et les côtes choisies quand tu calcules un itinéraire ou une boucle.</li></ul>
<h2>D'où viennent les données</h2>
<p>Les routes, sentiers et escaliers viennent d'<a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>, avec l'altitude de chaque point. Une côte est retenue à partir de 15 m de dénivelé. Longueur, dénivelé et pente sont calculés sur le tracé affiché, dans le sens de la montée. Les noms de communes viennent de l'API Découpage administratif de l'État.</p>
<h2>Éditeur</h2>
<p>Côte à côte est un site personnel, sans but commercial. Hébergeur : Google Ireland Limited, Gordon House, Barrow Street, Dublin 4, Irlande.</p>{who}"""
    site.page("confidentialite/", "Confidentialité et sources", "Ce que le site fait de tes données, les services utilisés et l'origine des chiffres.", body)


# --- images d'apercu ---
def preview(path, title, sub, p):
    from PIL import Image, ImageDraw, ImageFont
    W, H = 1200, 630
    im = Image.new("RGB", (W * 2, H * 2), "#ffffff"); d = ImageDraw.Draw(im)
    face = "/System/Library/Fonts/Avenir Next Condensed.ttc"
    if not os.path.exists(face):
        sys.exit("police des apercus absente : " + face)
    font = lambda size, i=0: ImageFont.truetype(face, size * 2, index=i)
    e, n = p["ele"], len(p["ele"]) - 1
    X, Y = (lambda t: t * W * 2), (lambda v: (H - 40 - (v - min(e)) / (max(e) - min(e)) * 270) * 2)
    for a, b, ea, eb, g in km_grades(p):
        L = p["length_m"]
        inner = [(X(i / n), Y(v)) for i, v in enumerate(e) if a / L < i / n < b / L]
        c = tuple(int(v) for v in tone(g)[4:-1].split(","))
        d.polygon([(X(a / L), H * 2), (X(a / L), Y(ea)), *inner, (X(b / L), Y(eb)), (X(b / L), H * 2)], fill=c)
    size = 118
    while d.textlength(title, font=font(size)) > 1080 * 2:
        size -= 4
    d.text((120, 70), title, font=font(size), fill="#17473a")
    d.text((124, 70 + size * 2 + 60), sub, font=font(50, 5), fill="#16221d")
    d.text((124, H * 2 - 100), "cote-a-cote.app", font=font(32), fill="#16221d")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    im.resize((W, H), Image.LANCZOS).quantize(128).save(path, optimize=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "firebase_deploy/public"))
    site = Site(ap.parse_args().out)
    for d in ("cols", "guides", "classement", "confidentialite"):
        shutil.rmtree(os.path.join(site.out, d), ignore_errors=True)
    site.urls.append(site.conf["site"] + "/")
    climbs, cols = load_climbs(), load_cols()
    cand = [p["B"] for p in climbs if p["elev_gain_m"] >= 300 and any(c[0] in COLS and sure(p, c) for c in cols if abs(p["T"][1] - c[2]) < 0.002)]
    times = build_cols(site, climbs, cols, communes(cand))
    build_guides(site, times)
    build_ranking(site, climbs, cols, communes)
    build_privacy(site)
    big = next(t for t in times if t[0] == "Col du Tourmalet")[2]
    preview(os.path.join(site.out, "apercu.png"), "Côte à côte", "Toutes les côtes de France, à vélo et à pied", big)
    shutil.copy(os.path.join(ROOT, "pages/style.css"), os.path.join(site.out, "style.css"))
    site.write("site.js", open(os.path.join(ROOT, "pages/site.js")).read().replace("@GA_ID@", site.conf["ga_id"]))
    base = site.conf["site"]
    site.write("sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "".join(f"<url><loc>{u}</loc><lastmod>{site.date}</lastmod></url>\n" for u in site.urls) + "</urlset>\n")
    site.write("robots.txt", f"User-agent: *\nAllow: /\n\nSitemap: {base}/sitemap.xml\n")
    site.write("llms.txt", f"""# Côte à côte

> Carte gratuite de toutes les côtes de France d'au moins 15 m de dénivelé, à vélo et à pied : longueur, pente, profil, revêtement et escaliers. Données OpenStreetMap.

Lien direct vers une recherche : {base}/#trouve=VILLE&l=LONGUEUR_EN_METRES&p=PENTE_EN_%&km=RAYON (exemple : {base}/#trouve=Tours&l=400&p=8&km=10)

## Pages
- [Cols]({base}/cols/): profil et pente kilomètre par kilomètre, versant par versant
- [Guides]({base}/guides/): s'entraîner en côte à pied ou à vélo, même en plaine
- [Classement]({base}/classement/): les montées les plus longues, les plus raides, les plus grands escaliers
- [Confidentialité et sources]({base}/confidentialite/): méthode de calcul et origine des données
""")
    site.page("404.html", "Page introuvable", "Cette page n'existe pas.", '<p class="lead">Cette adresse ne mène à rien. La carte, elle, est toujours là.</p><p><a class="btn" href="/">Ouvrir la carte</a></p>', index=False)
    print(len(site.urls), "pages dans", site.out)


if __name__ == "__main__":
    main()
