#!/usr/bin/env python3
"""
Costruisce i dati dei comprensori sciistici per l'app SkyPro, da pubblicare su GitHub Pages.

Fonti:
  - OpenSkiMap (https://openskimap.org): comprensori, piste e impianti derivati da OpenStreetMap,
    già collegati al comprensorio di appartenenza e con la quota su ogni punto.
  - Overpass API (OpenStreetMap): ristoranti, bar e rifugi, che OpenSkiMap non include.
Licenza dei dati: ODbL (© OpenStreetMap contributors, OpenSkiMap.org).

Uscita (cartella --out, di solito site/):
  v1/index.json               elenco dei comprensori (nome, nazione, regione, area, km di piste, file)
  v1/areas/<id>.json.deflate  un file per comprensorio: JSON compatto compresso con DEFLATE "raw" (RFC 1951),
                              lo stesso formato che iOS decomprime con NSData.decompressed(using: .zlib)

Formato di un comprensorio (v1):
  {"v":1, "id", "n": nome, "cc": nazione ISO, "r": regione, "updated": data dei dati,
   "runs":  [{"n": nome, "r": numero, "d": difficoltà, "c": [[lat, lon], ...]}],   dall'alto verso il basso
   "lifts": [{"n": nome, "r": numero, "k": tipo, "c": [[lat, lon], ...]}],         da valle a monte
   "pois":  [{"n": nome, "k": tipo, "c": [lat, lon]}]}

Uso:
  python3 scripts/build.py --out site                       # tutto (rifugi per le nazioni di POI_COUNTRIES)
  python3 scripts/build.py --out site --countries IT --no-pois   # prova veloce
Solo libreria standard di Python 3.10+.
"""
import argparse
import datetime as dt
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zlib
from collections import defaultdict

OPENSKIMAP = "https://tiles.openskimap.org/geojson"
OVERPASS_SERVERS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://z.overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
USER_AGENT = "SkyPro resort-data builder (https://github.com/; OpenSkiMap + OSM)"
# Nazioni per cui si cercano i rifugi con Overpass (le Alpi): le altre hanno solo piste e impianti.
POI_COUNTRIES = {"IT", "FR", "CH", "AT", "DE", "SI", "LI"}
DIFFICULTIES = {"novice", "easy", "intermediate", "advanced", "expert", "freeride"}
LIFT_KINDS = {"cable_car", "gondola", "chair_lift", "mixed_lift", "t-bar", "j-bar", "platter",
              "drag_lift", "rope_tow", "magic_carpet", "funicular"}


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def stream_features(name):
    """Legge un export GeoJSON di OpenSkiMap riga per riga (un Feature per riga): niente file da 1 GB in memoria."""
    req = urllib.request.Request(f"{OPENSKIMAP}/{name}.geojson", headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=600) as r:
        for raw in r:
            line = raw.decode("utf-8").strip().rstrip(",")
            # una riga per Feature, con i campi in ordine variabile; si salta l'intestazione della collezione
            if not line.startswith("{") or '"FeatureCollection"' in line[:60]:
                continue
            f = json.loads(line)
            if f.get("type") == "Feature":
                yield f


def lines_of(geometry):
    """Le linee di una geometria (LineString o MultiLineString), con [lon, lat, quota]."""
    t, c = geometry.get("type"), geometry.get("coordinates") or []
    if t == "LineString":
        return [c]
    if t == "MultiLineString":
        return c
    return []  # le aree (Polygon) non servono alla navigazione


def ele(p):
    return p[2] if len(p) > 2 and p[2] is not None else None


def compact(line):
    """[[lat, lon], ...] con 6 decimali (circa 10 cm), senza punti ripetuti."""
    out = []
    for p in line:
        q = [round(p[1], 6), round(p[0], 6)]
        if not out or out[-1] != q:
            out.append(q)
    return out


def clean_name(name):
    """"Kronplatz - Plan de Corones, Kronplatz, Plan de Corones" -> "Kronplatz - Plan de Corones":
    OpenSkiMap accoda i nomi alternativi già contenuti nel primo."""
    parts = [p.strip() for p in name.split(", ")]
    first = parts[0]
    if len(parts) > 1 and all(p.lower() in first.lower() for p in parts[1:]):
        return first
    return name


def area_ids(props):
    return [a["properties"]["id"] if "properties" in a else a.get("id") for a in props.get("skiAreas") or []]


def place(props):
    for p in props.get("places") or []:
        en = (p.get("localized") or {}).get("en") or {}
        return p.get("iso3166_1Alpha2"), en.get("region")
    return None, None


def length_km(line):
    km = 0.0
    for a, b in zip(line, line[1:]):
        dlat = (b[0] - a[0]) * 111.32
        dlon = (b[1] - a[1]) * 111.32 * math.cos(math.radians(a[0]))
        km += math.hypot(dlat, dlon)
    return km


def overpass(query, attempts=8):
    body = ("data=" + urllib.parse.quote(query, safe="")).encode()
    for i in range(attempts):
        url = OVERPASS_SERVERS[i % len(OVERPASS_SERVERS)]
        try:
            req = urllib.request.Request(url, data=body, headers={
                "User-Agent": USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if data[:1] == b"{":
                return json.loads(data)
            log("  risposta non valida da", url)
        except Exception as e:  # noqa: BLE001 - si riprova su un altro server
            log("  errore", url, e)
        time.sleep(min(60, 2 ** i))
    return None


def fetch_pois(boxes, cell=0.25):
    """Rifugi e ristoranti nelle celle (di `cell` gradi) che toccano i comprensori: poche richieste per regione."""
    cells = set()
    for s, w, n, e in boxes:
        for la in range(math.floor(s / cell), math.floor(n / cell) + 1):
            for lo in range(math.floor(w / cell), math.floor(e / cell) + 1):
                cells.add((la, lo))
    log(f"rifugi: {len(cells)} celle da {cell}°")
    pois = []
    for k, (la, lo) in enumerate(sorted(cells)):
        box = f"({la * cell},{lo * cell},{(la + 1) * cell},{(lo + 1) * cell})"
        q = (f'[out:json][timeout:120];(nwr["amenity"~"^(restaurant|cafe|bar|fast_food)$"]["name"]{box};'
             f'nwr["tourism"~"^(alpine_hut|wilderness_hut)$"]["name"]{box};);out center tags;')
        res = overpass(q)
        if res is None:
            log(f"  cella {box} saltata")
            continue
        for el in res.get("elements", []):
            t = el.get("tags", {})
            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            kind = t.get("amenity") or t.get("tourism")
            if lat is None or not t.get("name"):
                continue
            kind = {"alpine_hut": "hut", "wilderness_hut": "hut", "fast_food": "restaurant"}.get(kind, kind)
            pois.append({"n": t["name"], "k": kind, "c": [round(lat, 6), round(lon, 6)]})
        if k % 25 == 0:
            log(f"  {k + 1}/{len(cells)} celle, {len(pois)} punti")
        time.sleep(1)  # cortesia verso i server pubblici
    return pois


POI_KINDS = {"restaurant": "restaurant", "fast_food": "restaurant", "cafe": "cafe", "bar": "bar",
             "alpine_hut": "hut", "wilderness_hut": "hut"}


def pois_from_pbf(pbfs):
    """Rifugi e ristoranti dagli estratti OpenStreetMap (.osm.pbf, es. Geofabrik) con osmium: niente Overpass,
    niente code. Per gli edifici disegnati come area si usa il centro."""
    pois = []
    with tempfile.TemporaryDirectory() as tmp:
        for k, pbf in enumerate(pbfs):
            filtered = os.path.join(tmp, f"pois{k}.osm.pbf")
            seq = os.path.join(tmp, f"pois{k}.geojsonseq")
            log(f"osmium: filtro {pbf}")
            subprocess.run(["osmium", "tags-filter", pbf, "nwr/amenity=restaurant,cafe,bar,fast_food",
                            "nwr/tourism=alpine_hut,wilderness_hut", "-o", filtered, "--overwrite"], check=True)
            subprocess.run(["osmium", "export", filtered, "-f", "geojsonseq", "-o", seq, "--overwrite",
                            "--geometry-types=point,linestring,polygon"], check=True)
            pois += read_pois_geojsonseq(seq)
            log(f"  {len(pois)} punti")
    # stessi punti da estratti che si sovrappongono (Alpi e Italia)
    unique = {(p["n"], p["c"][0], p["c"][1]): p for p in pois}
    return list(unique.values())


def read_pois_geojsonseq(path):
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip().lstrip("\x1e")  # separatore di record RFC 8142
            if not line:
                continue
            f = json.loads(line)
            t = f.get("properties") or {}
            name = t.get("name")
            kind = POI_KINDS.get(t.get("amenity") or t.get("tourism"))
            if not name or not kind:
                continue
            g = f.get("geometry") or {}
            pts = g.get("coordinates")
            if g.get("type") == "Point":
                lon, lat = pts[0], pts[1]
            else:
                ring = pts[0] if g.get("type") == "Polygon" else pts
                if g.get("type") == "MultiPolygon":
                    ring = pts[0][0]
                if not ring:
                    continue
                lon = sum(p[0] for p in ring) / len(ring)
                lat = sum(p[1] for p in ring) / len(ring)
            out.append({"n": name, "k": kind, "c": [round(lat, 6), round(lon, 6)]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="site")
    ap.add_argument("--countries", default="", help="es. IT,CH: solo questi comprensori (vuoto = tutti)")
    ap.add_argument("--no-pois", action="store_true", help="senza rifugi (nessuna richiesta a Overpass)")
    ap.add_argument("--poi-countries", default=",".join(sorted(POI_COUNTRIES)),
                    help="nazioni per cui cercare i rifugi con Overpass (senza --pois-pbf)")
    ap.add_argument("--pois-pbf", action="append", default=[],
                    help="estratto OpenStreetMap .osm.pbf da cui prendere i rifugi con osmium (ripetibile)")
    args = ap.parse_args()
    only = {c.strip().upper() for c in args.countries.split(",") if c.strip()}
    poi_countries = {c.strip().upper() for c in args.poi_countries.split(",") if c.strip()}

    # 1. comprensori di sci alpino aperti
    areas = {}
    for f in stream_features("ski_areas"):
        p = f["properties"]
        if p.get("type") != "skiArea" or p.get("status") not in (None, "operating") or not p.get("name"):
            continue
        if "downhill" not in (p.get("activities") or []):
            continue
        cc, region = place(p)
        if only and cc not in only:
            continue
        areas[p["id"]] = {"id": p["id"], "n": clean_name(p["name"]), "cc": cc, "r": region, "runs": [], "lifts": []}
    log(f"comprensori: {len(areas)}")

    # 2. piste di discesa, orientate dall'alto verso il basso con la quota
    for f in stream_features("runs"):
        p = f["properties"]
        if "downhill" not in (p.get("uses") or []) or p.get("status") not in (None, "operating"):
            continue
        ids = [i for i in area_ids(p) if i in areas]
        if not ids:
            continue
        d = p.get("difficulty")
        d = "expert" if d == "extreme" else (d if d in DIFFICULTIES else "intermediate")
        for line in lines_of(f.get("geometry") or {}):
            if len(line) < 2:
                continue
            a, b = ele(line[0]), ele(line[-1])
            if a is not None and b is not None and a < b:
                line = list(reversed(line))
            run = {"n": p.get("name"), "r": p.get("ref"), "d": d, "c": compact(line)}
            for i in ids:
                areas[i]["runs"].append(run)
    log("piste lette")

    # 3. impianti, orientati da valle a monte
    for f in stream_features("lifts"):
        p = f["properties"]
        if p.get("status") not in (None, "operating"):
            continue
        kind = p.get("liftType")
        if kind not in LIFT_KINDS:
            continue
        ids = [i for i in area_ids(p) if i in areas]
        if not ids:
            continue
        for line in lines_of(f.get("geometry") or {}):
            if len(line) < 2:
                continue
            a, b = ele(line[0]), ele(line[-1])
            if a is not None and b is not None and a > b:
                line = list(reversed(line))
            lift = {"n": p.get("name"), "r": p.get("ref"), "k": kind, "c": compact(line)}
            for i in ids:
                areas[i]["lifts"].append(lift)
    log("impianti letti")

    # solo comprensori con almeno una pista; rettangolo che contiene piste e impianti
    usable = {}
    for a in areas.values():
        if not a["runs"]:
            continue
        pts = [c for x in a["runs"] + a["lifts"] for c in x["c"]]
        a["b"] = [min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)]
        usable[a["id"]] = a
    log(f"comprensori con piste: {len(usable)}")

    # 4. rifugi e ristoranti (Overpass), assegnati ai comprensori entro 800 m dal loro rettangolo
    for a in usable.values():
        a["pois"] = []
    if not args.no_pois:
        if args.pois_pbf:
            # dagli estratti: valgono per ogni comprensorio che cade nella loro zona
            pois = pois_from_pbf(args.pois_pbf)
            poi_countries = {a["cc"] for a in usable.values()}
        else:
            boxes = [a["b"] for a in usable.values() if a["cc"] in poi_countries]
            pois = fetch_pois(boxes)
        # indice a griglia per assegnare i punti ai comprensori senza confrontarli tutti con tutti
        grid = defaultdict(list)
        for p in pois:
            grid[(math.floor(p["c"][0] * 10), math.floor(p["c"][1] * 10))].append(p)
        pad = 800 / 111_320
        for a in usable.values():
            if a["cc"] not in poi_countries:
                continue
            s, w, n, e = a["b"]
            dlon = pad / max(0.2, math.cos(math.radians(s)))
            near = [p for la in range(math.floor((s - pad) * 10), math.floor((n + pad) * 10) + 1)
                    for lo in range(math.floor((w - dlon) * 10), math.floor((e + dlon) * 10) + 1)
                    for p in grid.get((la, lo), [])]
            a["pois"] = [p for p in near if s - pad <= p["c"][0] <= n + pad and w - dlon <= p["c"][1] <= e + dlon]

    # 5. scrittura
    today = dt.date.today().isoformat()
    os.makedirs(os.path.join(args.out, "v1", "areas"), exist_ok=True)
    index = []
    total = 0
    for a in sorted(usable.values(), key=lambda x: x["n"].lower()):
        doc = {"v": 1, "id": a["id"], "n": a["n"], "cc": a["cc"], "r": a["r"], "updated": today,
               "runs": a["runs"], "lifts": a["lifts"], "pois": a["pois"]}
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
        comp = zlib.compressobj(9, zlib.DEFLATED, -15)  # DEFLATE "raw", come NSData .zlib
        data = comp.compress(raw) + comp.flush()
        name = f"{a['id']}.json.deflate"
        with open(os.path.join(args.out, "v1", "areas", name), "wb") as fh:
            fh.write(data)
        total += len(data)
        km = sum(length_km(r["c"]) for r in a["runs"])
        index.append({"id": a["id"], "n": a["n"], "cc": a["cc"], "r": a["r"], "b": [round(x, 5) for x in a["b"]],
                      "km": round(km, 1), "lifts": len(a["lifts"]), "pois": len(a["pois"]),
                      "f": f"v1/areas/{name}", "size": len(data), "raw": len(raw)})
    meta = {"version": 1, "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "source": "OpenSkiMap.org e OpenStreetMap (Overpass)", "license": "ODbL",
            "attribution": "© OpenStreetMap contributors, OpenSkiMap.org", "areas": index}
    with open(os.path.join(args.out, "v1", "index.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, separators=(",", ":"))
    log(f"scritti {len(index)} comprensori, {total / 1e6:.1f} MB compressi")
    if total > 900e6:
        log("ATTENZIONE: oltre 900 MB, vicino al limite di 1 GB di GitHub Pages")


if __name__ == "__main__":
    main()
