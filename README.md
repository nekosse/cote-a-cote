# Côte à côte

Carte interactive des côtes cyclables, calculées automatiquement à partir
d'un export **[OpenStreetMap](https://www.openstreetmap.org/)** pré-traité
où chaque nœud porte déjà son altitude précise (tag `ele`) — pas de saisie
manuelle, pas de modèle numérique de terrain (MNT) à télécharger séparément.

Pour chaque tronçon de route, l'algorithme calcule la pente (régression
linéaire de l'altitude le long du tronçon, pas une simple moyenne de pentes
instantanées, pour ne pas amplifier le bruit), regroupe les tronçons en
pente continus en "côtes", et calcule pour chacune sa longueur, son
dénivelé positif, sa pente moyenne et un profil altimétrique coloré par
pente locale.

Site en ligne : **https://cote-a-cote-app.web.app** — 1 024 485 côtes,
France métropolitaine + Corse.

## Architecture

Le site est **100% statique, sans backend** : les côtes sont précalculées
une fois par un pipeline Python, encodées en tuiles vectorielles
([PMTiles](https://protomaps.com/pmtiles)), et servies telles quelles.
Le navigateur ne télécharge que les tuiles couvrant la zone visible (grâce
aux requêtes HTTP Range que PMTiles utilise), donc le coût ne grandit pas
avec la couverture géographique.

Deux architectures antérieures ont été essayées puis abandonnées :
- une architecture "live" (backend qui recalcule les côtes à la volée sur
  la zone visible du navigateur) — trop complexe à faire tenir à l'échelle
  nationale ;
- un premier pipeline statique qui téléchargeait un MNT (IGN RGE ALTI 5m)
  et interrogeait Overpass département par département — fonctionnel mais
  fragile (timeouts Overpass, bug de géocodage Nominatim sur "Savoie",
  Corse absente du catalogue RGE ALTI 5m) et lent (réseau + rate limiting).
  Remplacé par le pipeline actuel une fois qu'un export PBF avec altitude
  déjà intégrée par nœud est devenu disponible : plus de MNT à gérer, plus
  de requêtes réseau, couverture Corse incluse.

```
pipeline/   -> calcule les cotes (PBF pretraite -> GeoJSON), tuile par tuile
frontend/   -> carte MapLibre GL JS qui affiche les tuiles PMTiles
firebase_deploy/ -> config + fichiers deployes sur Firebase Hosting
```

### `pipeline/`

| Fichier | Rôle |
|---|---|
| `slope_map.py` | Bibliothèque coeur de l'algorithme (découpage en segments, calcul de pente, regroupement en côtes, profil altimétrique coloré par pente, export GeoJSON). Contient aussi un CLI (`python3 slope_map.py`) qui génère une carte Folium/Leaflet autonome pour une seule zone à partir d'un MNT+GeoPackage locaux (utile pour du debug rapide sans repasser par tout le pipeline PMTiles). |
| `build_from_pbf.py` | Pipeline principal. Lit un PBF déjà filtré aux tronçons routiers (`osmium tags-filter -o highways.pbf source.pbf w/highway`), lit tous les nœuds (coordonnées + altitude déjà présente), puis écrit les tronçons « compatibles vélo » dans un fichier par tuile géographique (grille régulière d'1° × 1°, pas de découpage administratif), **avec l'altitude de chacun de leurs sommets**. Chaque tuile est ensuite traitée indépendamment : l'altitude est échantillonnée par un KD-tree *local à la tuile* (plus aucun index global de 116 M de nœuds à recharger par processus, c'était ce qui saturait la RAM), puis `build_segments` / `build_climbs` de `slope_map.py` calculent les côtes. Les tuiles sont traitées en parallèle (`ProcessPoolExecutor`, démarrage `spawn` — `fork` fait planter la pile géospatiale ; 4 processus, ~1-2 Go chacun). Reprise automatique via `<out_dir>/tile_progress.json`. **Les tronçons sans nom sont inclus par défaut** (`--named-only` pour les exclure). |
| `add_endpoints.py` | Rattrapage : ajoute `bot` / `top` (extrémités basse et haute de chaque côte, « lon,lat ») à des GeoJSON de côtes **déjà calculés**, sans relancer le pipeline (~6 min contre ~3 h). Il reprend la logique de `slope_map._climb_ends` : les deux bouts du tracé, classés par altitude du nœud OSM le plus proche (≤ 150 m). Le sens de la ligne n'est pas fiable (la moitié des tracés partent du haut). ~96 % des côtes obtiennent un bas et un haut ; les autres sont ignorées pour l'itinéraire. Les nouveaux calculs de `build_from_pbf.py` les produisent déjà. `add_endpoints.py <highways.pbf> <dossier_in> <dossier_out>` |
| `merge_departments.py` | Fusionne plusieurs GeoJSON de côtes en un seul, avec des `idx` uniques (`merge_departments.py in1.geojson in2.geojson ... out.geojson`). Le nom date du découpage par département de l'ancien pipeline mais fonctionne pareil avec les tuiles actuelles. |

**Côtes et revêtement — règles**

- *Rues nommées* : regroupées par nom de rue et continuité, voies parallèles dédoublonnées, replats de raccord comptés dans les stats.
- *Tronçons sans nom* (pistes, sentiers, voies de service…) : chaînés en « brins » de bout en bout (on coupe aux carrefours), les portions en pente séparées de moins de 60 m forment une même côte, les fragments de moins de 150 m sont écartés. Nommés « Piste sans nom », « Sentier sans nom », etc.
- *Revêtement* : le tag OSM `surface` est propagé jusqu'à la côte (part de longueur par revêtement). Quand il manque, un revêtement **probable** est déduit du type de voie (routes → asphalte ; `track` selon `tracktype`, sinon terre ; `path` / `bridleway` → terre ; voies de service et `footway` non devinés) et marqué `~` dans les données, « (probable) » dans la fiche. Rien n'est affiché si moins de 30 % de la côte est renseignée ou déduite.
- Les `footway` sans `bicycle=yes`/`designated` restent exclus du calcul.

Usage :

```bash
osmium tags-filter -o highways.pbf source_osrm_pretraite.pbf w/highway --overwrite
python3 pipeline/build_from_pbf.py highways.pbf frontend/by_tile
python3 pipeline/merge_departments.py frontend/by_tile/climbs_*.geojson frontend/climbs_france.geojson
```

Le PBF source doit avoir un tag `ele` (altitude, en mètres) sur la quasi
totalité de ses nœuds — c'est le cas d'un export OSRM pré-traité avec
altitude intégrée. Sans ce tag, il faut repasser par un MNT + `slope_map.py`
directement (cf le CLI mentionné ci-dessus).

### Nouveau calcul par tracé (`network.py`, `detect.py`, `build.py`)

C'est le calcul utilisé par le site en ligne depuis décembre 2026. Il remplace
`build_from_pbf.py` + `add_endpoints.py`, gardés pour comparaison. Différences :

- **On suit la route, pas le nom.** À chaque carrefour, le tracé continue selon
  l'angle, le type de voie, la référence (`ref`, ex. D 111) et le nom ; les
  montées sont cherchées ensuite, dans les deux sens. Un rond-point est traversé.
- **Chaque voie n'utilise que l'altitude de ses propres nœuds**, jamais celle de
  la rue au-dessus ; le profil est lissé (30 m sur route, 15 m sur sentier).
- **Longueur, D+, pente et profil viennent du même tracé**, du bas vers le haut.
- **Vélo et à pied** : chemins piétons, sentiers interdits aux vélos et escaliers sont
  inclus. Sont ignorés les voies privées ou interdites (sauf si vélo ou piéton autorisé),
  allées privées, parkings, trottoirs, passages piétons et via ferrata.
- **Escaliers** : 15 m de dénivelé minimum, sans longueur minimale, volées séparées de
  30 m au plus regroupées, au moins 60 % de la longueur en marches. Le dénivelé vient du nombre de marches (`step_count` × 16,5 cm)
  quand il existe : l'altitude OSM en perd souvent la moitié. Propriété `steps` (0 =
  nombre inconnu), utilisée par la filtre « Escalier » et la fiche.

```bash
python3 pipeline/build.py _work_pbf/highways_france.pbf <dossier> --workers 3     # France
python3 pipeline/build.py _work_pbf/highways_france.pbf <dossier> --zones 5,45    # une zone
python3 -m unittest discover tests
```

Seul ce qui a changé est refait (cache dans `<dossier>/_cache`) : changer un seuil
de `detect.py` ne relance que la détection, un nouvel export OSM ne relance que
les zones dont le contenu diffère. Les zones débordent de 0,15° ; une côte est
rattachée à la zone de son pied. Une côte qui sort de plus de ~11 km de sa zone
peut encore être tronquée. La suite (fusion, tippecanoe, pmtiles) est inchangée.

France entière : ~17 min avec `--workers 3` (8 cœurs / 16 Go), 1 024 485 côtes, ~7 Go
de cache. Les sentiers et pistes sans nom ne sont gardés qu'à partir de 30 m de D+
et n'apparaissent qu'au zoom 11 : la sélection de zone aux zooms 9-10 ne les compte pas.

`frontend/compare.html` affiche ancien et nouveau côte à côte à partir de
`climbs_france_2026-11-09.pmtiles` et `climbs_france_2026-12-24.pmtiles`, non versionnés.

**Cyclable ou non** : chaque côte porte `bike` (1/0). Elle est non cyclable si plus de
20 % de sa longueur l'est d'après OSM (`sac_scale` au-delà de `hiking`, `mtb:scale` ≥ 3,
sentier peu visible, escaliers ; `bicycle=yes` l'emporte), ou si c'est un sentier à plus
de 20 % de moyenne. Ces côtes restent affichées par défaut (course à pied, trail) ; la
filtre « Cyclables » les retire, et une sortie qui en contient est calculée à pied.

**Liens partagés** : après un recalcul, le lien retrouve la côte par nom et longueur,
sinon par nom au même endroit (40 m), sinon toute côte passant à moins de 25 m du point.

### `frontend/`

| Fichier | Rôle |
|---|---|
| `pipeline/build_pages.py`, `pages/` | Pages statiques pour Google et les IA : cols (rapprochés des cols nommés d'OSM à 80 m et 15 m d'altitude près), guides (`pages/guides/*.html`), classement, confidentialité, `sitemap.xml`, `robots.txt`, `llms.txt`, images d'aperçu. `venv/bin/python pipeline/build_pages.py` réécrit tout dans `firebase_deploy/public` (40 s) ; à relancer après un recalcul des côtes. `COLS` et `GUIDES` listent les pages produites. **Mesure d'audience** : `ga_id` (Google Analytics, `G-…`) et `contact` dans `pages/config.json` ; vide = aucun bandeau ni cookie. Rien n'est chargé avant un accord, et l'adresse envoyée est privée de son `#`. |
| `interactive_departement.html` | Page unique du site (MapLibre GL JS + PMTiles, sans serveur). **Accueil** : grands classiques à l'échelle de la France, puis les plus grandes côtes visibles à l'écran dès qu'on zoome. **Recherche de lieu** : le texte saisi est envoyé au géocodeur de l'IGN (`data.geopf.fr`). **Zone et outils** : une zone est soit un lieu et un rayon (ville, position, domicile, centre de la carte), soit un dessin à main levée à partir du zoom 10 ; les trois outils ci-dessous s'y appliquent de la même façon. **Trouver** : longueur et pente ; lit directement les tuiles du zoom 10 autour d'un point, sans index séparé ; bornes des curseurs, répartition, raccourcis et réglage de départ (« Spécialité du coin ») viennent des côtes du lieu choisi (les sentiers sans nom, présents seulement au zoom 11, n'y figurent pas). **Fiche** : profil interactif (survol, mesure d'une portion, « Rejouer ») relié à la carte ; le tracé complet est recollé depuis les tuiles du zoom 11. **Enchaîner** : objectif de D+, côtes raides ou longues, puis itinéraire. **Boucle** : distance, D+, pratique et type de côtes ; des centaines d'ébauches sont tirées au hasard dans le navigateur (`sketch`), seule la meilleure est envoyée à BRouter, et l'écart mesuré corrige la suivante (4 demandes au plus par boucle) ; « Une autre boucle » évite les côtes et la direction déjà proposées. **Itinéraire et GPX** : liaisons calculées par le serveur public de BRouter (`brouter.de`, OpenStreetMap, sans clé ; 40 côtes au plus, par groupes de 10, il répond 403 si on le sollicite trop), à vélo ou à pied ; chaque montée garde le tracé et les altitudes de la côte ; signale les montées à contresens d'un sens unique, que les données des côtes ignorent ; fichier GPX 1.1 fabriqué dans le navigateur. **Filtres** : tout est affiché par défaut ; cyclables, escaliers, revêtement principal, avec le nombre de côtes à l'endroit regardé (ceux qui ne donneraient rien sont retirés ou grisés). **Lien vers une recherche** : `#trouve=Tours&l=400&p=8&km=10`. **Liens partageables** : `#c=lat,lon,longueur,D+,nom&bm=sat\|plan&f=asphalt,dirt&p=bike`, sans l'`idx` interne qui change à chaque calcul. Position et domicile restent dans le navigateur ; le point de départ choisi n'est transmis qu'à BRouter, au calcul de l'itinéraire. Relief : tuiles Tilezen (AWS), satellite : orthophotos IGN, les deux sans clé. C'est ce fichier qui est copié vers `firebase_deploy/public/index.html` au déploiement. |
| `range_server.py` | Serveur HTTP statique minimal supportant les requêtes Range, nécessaire pour tester les PMTiles en local (`http.server` standard ne les supporte pas). |

Les fichiers volumineux générés dans ce dossier (`climbs_*.geojson`,
`*.mbtiles`, `*.pmtiles`, `by_tile/`) ne sont **pas** versionnés (voir
`.gitignore`) — ils se régénèrent via le pipeline.

À noter : à bas niveau de zoom, `tippecanoe --drop-densest-as-needed`
masque une partie des côtes pour respecter les limites de taille des
tuiles vectorielles (~500 Ko / tuile) — c'est normal et volontaire, mais
c'est aussi pourquoi la sélection de zone n'est activée qu'à partir du
zoom 10, où plus aucune côte n'est masquée (vérifiable dans `strategies`,
`pmtiles show --metadata`), pour ne jamais donner un classement faussé.

### `firebase_deploy/`

Config Firebase Hosting (site `cote-a-cote-app`, cible `app`) + le dossier
`public/` réellement déployé. Déploiement :

```bash
cd firebase_deploy && firebase deploy --only hosting:app
```

## Pipeline complet (reproduire depuis zéro)

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

osmium tags-filter -o highways.pbf <source_osrm_pretraite.pbf> w/highway --overwrite
python3 pipeline/build.py highways.pbf frontend/by_tile_v2 --workers 3
python3 pipeline/merge_departments.py frontend/by_tile_v2/climbs_*.geojson frontend/climbs_france.geojson

cd frontend
tippecanoe -o climbs_france.mbtiles -zg --extend-zooms-if-still-dropping --drop-densest-as-needed -l climbs -f climbs_france.geojson --force
pmtiles convert climbs_france.mbtiles climbs_france.pmtiles --force

cp interactive_departement.html ../firebase_deploy/public/index.html
# nom versionne (ex: climbs_france_AAAA-MM-JJ.pmtiles) a reporter dans le html (TILES_URL) : le fichier est mis en
# cache 1h par les navigateurs, remplacer un fichier de meme nom casse la lecture PMTiles
cp climbs_france.pmtiles ../firebase_deploy/public/climbs_france_AAAA-MM-JJ.pmtiles
cd ../firebase_deploy && firebase deploy --only hosting:app
```

Nécessite en plus `osmium` (CLI, `brew install osmium-tool`), `tippecanoe`
et `pmtiles` (CLI) sur le PATH. Sur la France entière (~14M tronçons), le
calcul prend ~17 min (3 h avec l'ancien) sur une machine à 8 cœurs / 16 Go. Pour interrompre un run, tuer aussi les processus `multiprocessing.spawn` (`pkill -f multiprocessing.spawn`), sinon ils restent en vie en orphelins avec leur mémoire.
