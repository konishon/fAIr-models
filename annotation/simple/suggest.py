"""Suggests a roof label for one footprint part, learned from the labels saved so far.

Needs the CUDA environment (torch, timm, GDAL):
    .annot-env/bin/python annotation/simple/suggest.py --port 8781

Binds 127.0.0.1 only; the annotator server forwards /api/suggest here.
Embedding: DINOv3 ViT-S/16 (checkpoints/dinov3_vits16_*.pth) over an imagery crop of the part.
Classifier: softmax regression on those embeddings, retrained when roof_labels.geojson changes.
Suggestions are a hint for the annotator, not labels.
"""

import argparse
import json
import math
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import timm
import torch
import torch.nn.functional as F
from osgeo import gdal, osr
from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CKPT = ROOT / "checkpoints/dinov3_vits16_pretrain_lvd1689m-08c60483.pth"
RASTER = ROOT / "data/tokha/tiles/ortho.vrt"
LABELS = ROOT / "data/tokha/roof_labels.geojson"
# must match CLASSES in server.py
CLASSES = ["cgi", "concrete", "tile", "thatch", "other", "solar_panel", "water_tank", "toughened_glass",
           "stone_slate", "wood_planks", "mud"]
NORM_MEAN = np.array((0.4296737853453577, 0.4001659668453235, 0.34333372802741474), dtype=np.float32)
NORM_STD = np.array((0.2056069389373208, 0.16738555558380538, 0.1598986422586595), dtype=np.float32)
MARGIN_M = 2.0       # imagery context around the part
MIN_PER_CLASS = 2    # classes with fewer examples are left out of training

device = "cuda" if torch.cuda.is_available() else "cpu"
gpu_lock = threading.Lock()  # one inference at a time


def load_encoder():
    """DINOv3 ViT-S/16 with the checkpoint's keys mapped to timm's names."""
    m = timm.create_model("vit_small_patch16_dinov3_qkvb", pretrained=False, num_classes=0)
    sd = torch.load(CKPT, map_location="cpu", weights_only=True)
    d = 384
    new = {}
    for k, v in sd.items():
        if k.endswith("attn.qkv.bias_mask") or k == "mask_token":
            continue
        if k.endswith("attn.qkv.bias"):  # DINOv3 zeroes the key bias with bias_mask
            eff = v * sd[k + "_mask"]
            new[k.replace("qkv.bias", "q_bias")] = eff[:d]
            new[k.replace("qkv.bias", "v_bias")] = eff[2 * d:]
            continue
        if k == "storage_tokens":
            k = "reg_token"
        k = k.replace(".ls1.gamma", ".gamma_1").replace(".ls2.gamma", ".gamma_2")
        new[k] = v
    missing, unexpected = m.load_state_dict(new, strict=False)
    unexpected = [u for u in unexpected if "rope" not in u]
    if missing or unexpected:
        raise RuntimeError(f"DINOv3 weights do not match: missing={missing} unexpected={unexpected}")
    return m.eval().to(device)


class Imagery:
    """Reads the RGB crop under a lon/lat box straight from the VRT."""

    def __init__(self, path):
        self.ds = gdal.Open(str(path))
        self.gt = self.ds.GetGeoTransform()
        src = osr.SpatialReference()
        src.ImportFromEPSG(4326)
        src.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        dst = osr.SpatialReference()
        dst.ImportFromWkt(self.ds.GetProjection())
        dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        self.ct = osr.CoordinateTransformation(src, dst)

    def crop(self, w, s, e, n):
        m_lat = MARGIN_M / 110_540
        m_lon = MARGIN_M / (111_320 * math.cos(math.radians((s + n) / 2)))
        corners = [(w - m_lon, s - m_lat), (e + m_lon, s - m_lat), (e + m_lon, n + m_lat), (w - m_lon, n + m_lat)]
        xy = [self.ct.TransformPoint(x, y)[:2] for x, y in corners]
        xs, ys = [p[0] for p in xy], [p[1] for p in xy]
        gt = self.gt
        c0, c1 = math.floor((min(xs) - gt[0]) / gt[1]), math.ceil((max(xs) - gt[0]) / gt[1])
        ra, rb = (min(ys) - gt[3]) / gt[5], (max(ys) - gt[3]) / gt[5]
        r0, r1 = math.floor(min(ra, rb)), math.ceil(max(ra, rb))
        c0, r0 = max(c0, 0), max(r0, 0)
        c1, r1 = min(c1, self.ds.RasterXSize), min(r1, self.ds.RasterYSize)
        if c1 <= c0 or r1 <= r0:
            raise ValueError("footprint is outside the imagery")
        arr = self.ds.ReadAsArray(c0, r0, c1 - c0, r1 - r0, band_list=[1, 2, 3])  # (3, h, w) uint8
        return np.ascontiguousarray(np.transpose(arr, (1, 2, 0)))


def to_input(hwc):
    img = Image.fromarray(hwc).resize((224, 224), Image.BILINEAR)
    x = (np.asarray(img, dtype=np.float32) / 255.0 - NORM_MEAN) / NORM_STD
    return torch.from_numpy(x.transpose(2, 0, 1).copy())


def bbox_of(geom):
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    pts = [p for poly in polys for p in poly[0]]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


class Model:
    def __init__(self):
        self.encoder = load_encoder()
        self.imagery = Imagery(RASTER)
        self.emb = {}          # bbox -> embedding (numpy), cached across retrains
        self.mtime = None
        self.fit_state = None  # (classes, mu, sd, W, b, cv, counts) or None
        self.lock = threading.Lock()

    def embed(self, bbox):
        key = tuple(round(v, 7) for v in bbox)
        if key not in self.emb:
            crop = self.imagery.crop(*bbox)
            x = to_input(crop)[None].to(device)
            with torch.no_grad():
                self.emb[key] = self.encoder(x)[0].float().cpu().numpy()
        return self.emb[key]

    def examples(self):
        doc = json.loads(LABELS.read_text(encoding="utf-8")) if LABELS.exists() else {"features": []}
        out = []
        for f in doc["features"]:
            p = f["properties"]
            if p.get("roof_type") in CLASSES:
                out.append((bbox_of(f["geometry"]), p["roof_type"]))
        return out

    def state(self):
        """Current classifier; retrains when the labels file has changed."""
        mtime = LABELS.stat().st_mtime if LABELS.exists() else 0
        with self.lock:
            if mtime != self.mtime:
                self.fit_state = self.train()
                self.mtime = mtime
            return self.fit_state

    def train(self):
        ex = self.examples()
        counts = {c: sum(1 for _, y in ex if y == c) for c in CLASSES}
        keep = [c for c in CLASSES if counts[c] >= MIN_PER_CLASS]
        if len(keep) < 2:
            return None
        ex = [(b, y) for b, y in ex if y in keep]
        X = torch.tensor(np.stack([self.embed(b) for b, _ in ex]))
        y = torch.tensor([keep.index(lbl) for _, lbl in ex])
        mu, sd, W, bias = fit(X, y, len(keep))
        cv = cv_accuracy(X, y, len(keep)) if len(ex) >= 10 else None
        return keep, mu, sd, W, bias, cv, {c: counts[c] for c in keep}

    def suggest(self, bbox):
        with gpu_lock:
            st = self.state()
        if st is None:
            return {"ready": False,
                    "message": f"Need at least {MIN_PER_CLASS} labelled parts in two classes before suggesting."}
        classes, mu, sd, W, bias, cv, counts = st
        with gpu_lock:
            x = torch.tensor(self.embed(bbox))
        p = F.softmax(((x - mu) / sd) @ W + bias, dim=0)
        order = p.argsort(descending=True)[:5].tolist()
        return {"ready": True, "suggestions": [{"label": classes[i], "p": round(float(p[i]), 3)} for i in order],
                "cv_accuracy": None if cv is None else round(cv, 3), "examples": counts}


def fit(X, y, C, steps=300):
    """Softmax regression with class weights and a small L2 penalty."""
    mu, sd = X.mean(0), X.std(0) + 1e-6
    Xn = (X - mu) / sd
    counts = torch.bincount(y, minlength=C).float().clamp(min=1)
    weight = (counts.sum() / (C * counts)).to(device)
    W = torch.zeros(X.shape[1], C, device=device, requires_grad=True)
    b = torch.zeros(C, device=device, requires_grad=True)
    opt = torch.optim.Adam([W, b], lr=0.05)
    Xn, yd = Xn.to(device), y.to(device)
    for _ in range(steps):
        opt.zero_grad()
        loss = F.cross_entropy(Xn @ W + b, yd, weight=weight) + 1e-3 * (W * W).sum()
        loss.backward()
        opt.step()
    return mu, sd, W.detach().cpu(), b.detach().cpu()


def cv_accuracy(X, y, C, folds=5):
    """Held-out accuracy: how often the suggestion is right on parts it was not trained on."""
    n = len(y)
    idx = torch.randperm(n, generator=torch.Generator().manual_seed(0))
    hits = 0
    for f in range(folds):
        te = idx[f::folds]
        tr = torch.ones(n, dtype=torch.bool)
        tr[te] = False
        mu, sd, W, b = fit(X[tr], y[tr], C, steps=200)
        pred = (((X[te] - mu) / sd) @ W + b).argmax(1)
        hits += int((pred == y[te]).sum())
    return hits / n


def make_handler(model):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_json(self, obj, status=200):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            u = urlparse(self.path)
            if u.path != "/suggest":
                return self.send_json({"error": "not found"}, 404)
            try:
                w, s, e, n = (float(v) for v in parse_qs(u.query)["bbox"][0].split(","))
            except (KeyError, ValueError, IndexError):
                return self.send_json({"error": "bbox=w,s,e,n required"}, 400)
            try:
                return self.send_json(model.suggest((w, s, e, n)))
            except (ValueError, KeyError, IndexError) as err:
                return self.send_json({"error": str(err)}, 422)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8781)
    a = ap.parse_args()
    model = Model()
    print(f"suggestion service on device {device}; http://127.0.0.1:{a.port}/suggest?bbox=w,s,e,n", flush=True)
    ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(model)).serve_forever()


if __name__ == "__main__":
    main()
