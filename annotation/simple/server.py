"""Standalone roof-type annotator: footprints over a tiled GeoTIFF, split, roof type.

    .tiles-env/bin/python annotation/simple/server.py --port 8780
    .tiles-env/bin/python annotation/simple/server.py --selftest

Reads the raster and footprints. Writes only the labels file (default
data/tokha/roof_labels.geojson). Binds 127.0.0.1 only.
"""

import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
from tile_server import make_handler  # reuse the XYZ tile route

CLASSES = ["cgi", "concrete", "tile", "thatch", "other", "solar_panel", "water_tank", "toughened_glass",
           "stone_slate", "wood_planks", "mud"]
# ponytail: bare NaN/Infinity in attribute values breaks json; map them to null
NAN = re.compile(r"(?<=[:\[,])\s*(nan|-?inf)(?=\s*[,\]}])")
EMPTY = b'{"type":"FeatureCollection","features":[]}'
MAX_PARTS = 50
SUGGEST_URL = "http://127.0.0.1:8781"  # suggest.py, run with .annot-env


def load_footprints(path):
    text = NAN.sub(" null", Path(path).read_text(encoding="utf-8"))
    out = {}
    for f in json.loads(text)["features"]:
        xid = (f.get("properties") or {}).get("xid")
        if not f.get("geometry") or xid is None:
            continue
        bid = str(int(xid))
        if bid in out:
            raise ValueError(f"duplicate xid {bid}")
        out[bid] = f["geometry"]
    return out


def polygons(geom):
    return geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]


def centroid(geom):
    pts = [pt for poly in polygons(geom) for pt in poly[0]]  # outer rings only
    return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)


def build_tiles(footprints, bounds, tile_m):
    """Group buildings by the grid cell of their centroid. Returns (tiles, skipped)."""
    w, s, e, n = bounds
    dlat = tile_m / 110_540
    dlon = tile_m / (111_320 * math.cos(math.radians((s + n) / 2)))
    cells, skipped = {}, 0
    for bid, geom in footprints.items():
        lon, lat = centroid(geom)
        if not (w <= lon < e and s <= lat < n):
            skipped += 1
            continue
        cells.setdefault((int((n - lat) // dlat), int((lon - w) // dlon)), []).append(bid)
    tiles = []
    for row, col in sorted(cells):
        tiles.append({
            "i": len(tiles),
            "bbox": [w + col * dlon, n - (row + 1) * dlat, w + (col + 1) * dlon, n - row * dlat],
            "ids": sorted(cells[(row, col)]),
        })
    return tiles, skipped


def clean_parts(parts):
    if not isinstance(parts, list) or not 0 < len(parts) <= MAX_PARTS:
        raise ValueError("parts must be a list of 1..%d items" % MAX_PARTS)
    out = []
    for p in parts:
        rt, g = p.get("roof_type"), p.get("geometry")
        if rt is not None and rt not in CLASSES:
            raise ValueError(f"unknown roof_type {rt!r}")
        if not isinstance(g, dict) or g.get("type") not in ("Polygon", "MultiPolygon"):
            raise ValueError("geometry must be Polygon or MultiPolygon")
        out.append({"roof_type": rt, "geometry": g})
    return out


def geom_bbox(geom):
    pts = [pt for poly in polygons(geom) for pt in poly[0]]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


class Store:
    def __init__(self, footprints, tiles, bounds, labels):
        self.fp, self.tiles, self.bounds, self.labels = footprints, tiles, bounds, labels
        self.bbox = {bid: geom_bbox(g) for bid, g in footprints.items()}
        self.order = [bid for t in tiles for bid in t["ids"]]  # tile by tile, the Next order
        self.parts = {}  # building_id -> [{roof_type, geometry}]; absent = untouched
        self.lock = threading.Lock()
        if labels.exists():
            for f in json.loads(labels.read_text(encoding="utf-8"))["features"]:
                p = f["properties"]
                self.parts.setdefault(p["building_id"], []).append(
                    {"roof_type": p.get("roof_type"), "geometry": f["geometry"]})

    def done(self, bid):
        ps = self.parts.get(bid)
        return bool(ps) and all(p["roof_type"] for p in ps)

    def summary(self):
        tiles = [{"i": t["i"], "bbox": t["bbox"], "n": len(t["ids"]),
                  "done": sum(self.done(b) for b in t["ids"])} for t in self.tiles]
        return {"bounds": self.bounds, "tiles": tiles,
                "total": sum(t["n"] for t in tiles), "done": sum(t["done"] for t in tiles)}

    def building(self, bid):
        return {"building_id": bid, "bbox": self.bbox[bid],
                "parts": self.parts.get(bid) or [{"roof_type": None, "geometry": self.fp[bid]}]}

    def in_view(self, w, s, e, n, limit=3000):
        out = []
        for bid, (x0, y0, x1, y1) in self.bbox.items():
            if x1 >= w and x0 <= e and y1 >= s and y0 <= n:
                out.append(self.building(bid))
                if len(out) >= limit:
                    break
        return out

    def nav(self):
        return {"order": self.order, "done": [b for b in self.order if self.done(b)]}

    def save(self, bid, parts):
        if bid not in self.fp:
            raise ValueError(f"unknown building {bid}")
        parts = clean_parts(parts)
        with self.lock:
            if len(parts) == 1 and parts[0]["roof_type"] is None:
                self.parts.pop(bid, None)  # back to untouched
            else:
                self.parts[bid] = parts
            self.write()

    def counts(self):
        """Number of labelled parts per label, across all footprints."""
        out = {c: 0 for c in CLASSES}
        for ps in self.parts.values():
            for p in ps:
                if p["roof_type"]:
                    out[p["roof_type"]] += 1
        return out

    def import_labels(self, doc):
        """Replace the parts of each building in a labels GeoJSON. Other buildings are untouched."""
        if not isinstance(doc, dict) or not isinstance(doc.get("features"), list):
            raise ValueError("expected a GeoJSON FeatureCollection")
        grouped = {}
        for f in doc["features"]:
            p = f.get("properties") or {}
            grouped.setdefault(str(p.get("building_id")), []).append(
                (int(p.get("part", 0)), {"roof_type": p.get("roof_type"), "geometry": f.get("geometry")}))
        new, skipped = {}, 0
        for bid, items in grouped.items():
            if bid not in self.fp:
                skipped += 1
                continue
            new[bid] = clean_parts([p for _, p in sorted(items, key=lambda t: t[0])])
        with self.lock:
            backup = None
            if self.labels.exists():
                backup = self.labels.with_name(
                    f"{self.labels.stem}.before-import-{time.strftime('%Y%m%d-%H%M%S')}.geojson")
                shutil.copy2(self.labels, backup)
            for bid, parts in new.items():
                if len(parts) == 1 and parts[0]["roof_type"] is None:
                    self.parts.pop(bid, None)
                else:
                    self.parts[bid] = parts
            self.write()
        return {"buildings": len(new), "parts": sum(len(p) for p in new.values()),
                "skipped_unknown": skipped, "backup": str(backup) if backup else None}

    def reset(self, bid):
        if bid not in self.fp:
            raise ValueError(f"unknown building {bid}")
        with self.lock:
            self.parts.pop(bid, None)  # back to one untouched part
            self.write()
        return self.building(bid)

    def write(self):  # caller holds lock
        feats = [{"type": "Feature", "properties": {"building_id": bid, "part": i, "roof_type": p["roof_type"]},
                  "geometry": p["geometry"]}
                 for bid in sorted(self.parts) for i, p in enumerate(self.parts[bid])]
        doc = {"type": "FeatureCollection", "name": "roof_labels",
               "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
               "features": feats}
        tmp = self.labels.with_name(self.labels.name + ".tmp")
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        os.replace(tmp, self.labels)


def make_app(store, raster, html):
    Base = make_handler(raster)

    class App(Base):
        def send(self, body, kind="application/json", status=200):
            body = body if isinstance(body, bytes) else body.encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            route = self.path.split("?")[0]
            if route == "/":
                return self.send(html, "text/html; charset=utf-8")
            if route == "/api/tiles":
                return self.send(json.dumps(store.summary()))
            if route == "/api/nav":
                return self.send(json.dumps(store.nav()))
            if route == "/api/buildings":
                q = parse_qs(self.path.partition("?")[2])
                try:
                    w, s, e, n = (float(v) for v in q["bbox"][0].split(","))
                except (KeyError, ValueError, IndexError):
                    return self.send('{"error":"bbox=w,s,e,n required"}', status=400)
                return self.send(json.dumps(store.in_view(w, s, e, n)))
            m = re.fullmatch(r"/api/building/(\d+)", route)
            if m:
                if m[1] not in store.fp:
                    return self.send('{"error":"unknown building"}', status=404)
                return self.send(json.dumps(store.building(m[1])))
            if route == "/api/suggest":  # forwarded to the CUDA suggestion service on localhost
                try:
                    with urllib.request.urlopen(f"{SUGGEST_URL}/{route.rsplit('/', 1)[1]}?{self.path.partition('?')[2]}", timeout=120) as r:
                        return self.send(r.read())
                except urllib.error.HTTPError as err:
                    return self.send(err.read(), status=err.code)
                except OSError:
                    return self.send('{"ready": false, "message": "Suggestion service is not running."}')
            if route == "/api/counts":
                return self.send(json.dumps(store.counts()))
            if route == "/api/export":
                data = store.labels.read_bytes() if store.labels.exists() else EMPTY
                return self.send(data, "application/geo+json")
            return super().do_GET()  # /tiles/{z}/{x}/{y}.png

        def do_POST(self):
            route = self.path.split("?")[0]
            if route not in ("/api/building", "/api/reset", "/api/import"):
                return self.send('{"error":"not found"}', status=404)
            n = int(self.headers.get("Content-Length") or 0)
            limit = 50_000_000 if route == "/api/import" else 2_000_000
            if not 0 < n <= limit:
                return self.send('{"error":"bad size"}', status=413)
            try:
                body = json.loads(self.rfile.read(n))
                if route == "/api/import":
                    return self.send(json.dumps(store.import_labels(body)))
                bid = str(body["building_id"])
                if route == "/api/reset":
                    return self.send(json.dumps(store.reset(bid)))
                store.save(bid, body["parts"])
            except (ValueError, KeyError, TypeError, AttributeError) as err:
                return self.send(json.dumps({"error": str(err)}), status=400)
            return self.send('{"ok":true}')

    return App


def selftest():
    assert json.loads(NAN.sub(" null", '{"a": nan, "b": [1, -inf]}')) == {"a": None, "b": [1, None]}

    def sq(x, y):
        return {"type": "MultiPolygon", "coordinates": [[[[x, y], [x + .001, y], [x + .001, y + .001], [x, y + .001], [x, y]]]]}

    fp = {"1": sq(85.005, 27.995), "2": sq(85.015, 27.985), "3": sq(85.0, 28.5)}  # 3 is outside bounds
    tiles, skipped = build_tiles(fp, (85.0, 27.9, 85.1, 28.0), 1105.4)
    assert skipped == 1 and len(tiles) == 2
    assert tiles[0]["ids"] == ["1"] and tiles[1]["ids"] == ["2"], tiles

    with tempfile.TemporaryDirectory() as tmp:
        labels = Path(tmp) / "labels.geojson"
        store = Store(fp, tiles, [85.0, 27.9, 85.1, 28.0], labels)
        store.save("1", [{"roof_type": "cgi", "geometry": sq(85.005, 27.995)},
                         {"roof_type": None, "geometry": sq(85.006, 27.995)}])
        assert store.summary()["done"] == 0
        assert store.order == ["1", "2"]
        assert [b["building_id"] for b in store.in_view(85.0, 27.9, 85.1, 28.0)] == ["1", "2"]
        assert [b["building_id"] for b in store.in_view(85.0, 27.99, 85.01, 28.0)] == ["1"]
        store.save("1", [{"roof_type": "tile", "geometry": sq(85.005, 27.995)}])
        again = Store(fp, tiles, [85.0, 27.9, 85.1, 28.0], labels)
        assert again.summary()["done"] == 1 and again.parts["1"][0]["roof_type"] == "tile"
        store.save("1", [{"roof_type": None, "geometry": sq(85.005, 27.995)}])
        assert "1" not in store.parts  # untouched again
        res = store.import_labels({"type": "FeatureCollection", "features": [
            {"type": "Feature", "properties": {"building_id": "1", "part": 0, "roof_type": "cgi"}, "geometry": sq(85.005, 27.995)},
            {"type": "Feature", "properties": {"building_id": "999", "part": 0, "roof_type": "tile"}, "geometry": sq(85.0, 27.9)},
        ]})
        assert res["buildings"] == 1 and res["skipped_unknown"] == 1, res
        assert store.parts["1"][0]["roof_type"] == "cgi"
        assert any(p.name.startswith("labels.before-import") for p in Path(tmp).iterdir())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raster", default=ROOT / "data/tokha/tiles/ortho.vrt")
    ap.add_argument("--footprints", default=ROOT / "data/tokha/Tokha Building.geojson")
    ap.add_argument("--labels", default=ROOT / "data/tokha/roof_labels.geojson")
    ap.add_argument("--tile-m", type=float, default=250, help="tile size in metres")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        selftest()
        print("selftest ok")
        return

    from rio_tiler.io import Reader
    with Reader(str(a.raster)) as r:
        bounds = list(r.get_geographic_bounds("EPSG:4326"))
    footprints = load_footprints(a.footprints)
    tiles, skipped = build_tiles(footprints, bounds, a.tile_m)
    store = Store(footprints, tiles, bounds, Path(a.labels))
    html = (HERE / "index.html").read_bytes()
    print(f"{len(footprints)} footprints, {len(tiles)} tiles, {skipped} outside imagery")
    print(f"labels: {a.labels}")
    print(f"open http://127.0.0.1:{a.port}/")
    ThreadingHTTPServer(("127.0.0.1", a.port), make_app(store, a.raster, html)).serve_forever()


if __name__ == "__main__":
    main()
