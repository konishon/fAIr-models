"""Geospatial grid and validity checks without a DINO checkpoint or ZenML server."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from pyproj import Transformer
from rasterio.enums import ColorInterp
from rasterio.transform import from_origin
from shapely.geometry import box, shape
from shapely.ops import transform, unary_union

from models.dinov3s_roof_type.data import NORM_MEAN, NORM_STD, Labels, spatial_split
from models.dinov3s_roof_type.inference import WorkingScene, model_grid, predict_paths


class ConstantRoofSession:
    def __init__(self, metadata=None):
        self.metadata = (
            metadata if metadata is not None else {"roof.gsd_m": "0.1", "roof.working_crs": json.dumps("EPSG:32645")}
        )
        self.images = []

    def get_modelmeta(self):
        return SimpleNamespace(custom_metadata_map=self.metadata)

    def get_inputs(self):
        return [SimpleNamespace(name="image")]

    def run(self, outputs, inputs):
        image = inputs["image"]
        assert image.shape == (1, 3, 256, 256)
        self.images.append(image.copy())
        logits = np.zeros((1, 6, 256, 256), dtype=np.float32)
        logits[:, 1] = 10
        return [logits]


def write_scene(path, gsd, mask_kind="internal", **overrides):
    width, height = round(30 / gsd), round(17.2 / gsd)
    rgb = np.full((3, height, width), 100, dtype=np.uint8)
    valid = np.full((height, width), 255, dtype=np.uint8)
    valid[round(4 / gsd) : round(6 / gsd), round(8 / gsd) : round(10 / gsd)] = 0
    rgb[:, valid == 0] = 255
    profile = dict(
        driver="GTiff",
        width=width,
        height=height,
        count=4 if mask_kind == "alpha" else 3,
        dtype="uint8",
        crs="EPSG:32645",
        transform=from_origin(340150, 3070150, gsd, gsd),
    )
    if mask_kind == "nodata":
        profile["nodata"] = 255
    profile.update(overrides)
    with rasterio.open(path, "w", **profile) as target:
        target.write(rgb, indexes=[1, 2, 3])
        if mask_kind == "internal":
            target.write_mask(valid)
        elif mask_kind == "alpha":
            target.write(valid, indexes=4)
            target.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)
    return path


def metric_geometry(prediction):
    projection = Transformer.from_crs("EPSG:4326", "EPSG:32645", always_xy=True)
    return unary_union([transform(projection.transform, shape(f["geometry"])) for f in prediction["features"]])


@pytest.mark.parametrize("mask_kind", ["internal", "alpha", "nodata"])
def test_same_scene_two_resolutions_preserves_grid_masks_and_polygon_bounds(tmp_path, mask_kind):
    fine = write_scene(tmp_path / "fine.tif", 0.1, mask_kind)
    coarse = write_scene(tmp_path / "coarse.tif", 0.2, mask_kind)
    results = []
    for path in (fine, coarse):
        session = ConstantRoofSession()
        results.append(metric_geometry(predict_paths(session, [path])))
        assert len(session.images) == 2  # Full window and partial right/bottom edge, never whole-scene resizing.
        scene = WorkingScene([path], *model_grid(session.metadata))
        image, valid = scene.read(rasterio.windows.Window(0, 0, 256, 256))
        assert scene.transform.a == 0.1 and scene.transform.e == -0.1
        expected = (100 / 255 - np.asarray(NORM_MEAN)) / np.asarray(NORM_STD)
        np.testing.assert_allclose(image[0, :, valid], np.broadcast_to(expected, (valid.sum(), 3)), atol=1e-6)
        assert not valid[172:].any()
    expected_area = box(340150, 3070150 - 17.2, 340180, 3070150).difference(box(340158, 3070144, 340160, 3070146))
    # Round-trip projection error only; the two-resolution scene has aligned mask boundaries.
    assert results[0].symmetric_difference(results[1]).area < 1e-5
    assert results[0].symmetric_difference(expected_area).area < 1e-5


@pytest.mark.parametrize("value", [None, 0, -1, float("nan"), float("inf"), True])
def test_unknown_or_invalid_model_scale_is_rejected(value):
    session = ConstantRoofSession({"roof.gsd_m": json.dumps(value), "roof.working_crs": '"EPSG:32645"'})
    with pytest.raises(ValueError, match=r"GSD|training grid"):
        predict_paths(session, [])


@pytest.mark.parametrize("crs", [None, "EPSG:4326", "EPSG:2263", "invalid-crs"])
def test_unknown_or_nonmetric_model_crs_is_rejected(crs):
    session = ConstantRoofSession({"roof.gsd_m": "0.1", "roof.working_crs": json.dumps(crs)})
    with pytest.raises(ValueError, match=r"CRS|training grid"):
        predict_paths(session, [])


def test_missing_grid_metadata_is_rejected():
    with pytest.raises(ValueError, match="re-export"):
        predict_paths(ConstantRoofSession({}), [])


@pytest.mark.parametrize("overrides", [{"crs": None}, {"transform": rasterio.Affine.identity()}, {"dtype": "uint16"}])
def test_invalid_source_grid_is_rejected(tmp_path, overrides):
    path = write_scene(tmp_path / "invalid.tif", 0.1, **overrides)
    with pytest.raises(ValueError, match="geotransform"):
        predict_paths(ConstantRoofSession(), [path])


def test_fully_masked_source_skips_model(tmp_path):
    path = write_scene(tmp_path / "empty.tif", 0.1)
    with rasterio.open(path, "r+") as target:
        target.write_mask(np.zeros(target.shape, dtype=np.uint8))
    session = ConstantRoofSession()
    assert predict_paths(session, [path])["features"] == []
    assert not session.images


def test_untagged_training_rejects_mixed_effective_scales(generate_toy_dataset, tmp_path):
    paths = []
    for index, original in enumerate(sorted(generate_toy_dataset["chips"].glob("*.tif"))):
        path = tmp_path / f"untagged-{index}.tif"
        with rasterio.open(original) as source:
            profile = source.profile
            if index == 0:
                profile["transform"] = source.transform * rasterio.Affine.scale(2)
            with rasterio.open(path, "w", **profile) as target:
                target.write(source.read())
        paths.append(path)
    with pytest.raises(ValueError, match="different effective GSD"):
        spatial_split(paths, Labels(generate_toy_dataset["labels"]), {})


class ConflictingWindowSession(ConstantRoofSession):
    def run(self, outputs, inputs):
        image = inputs["image"]
        self.images.append(image.copy())
        p = [1e-9, 0.9, 0.099, 0.001, 1e-9, 1e-9] if image[0, 0, 0, 0] < 0 else [1e-9, 0.001, 0.2, 0.799, 1e-9, 1e-9]
        return [np.broadcast_to(np.log(p)[None, :, None, None], (1, 6, 256, 256)).copy()]


def gradient_scene(tmp_path):
    path = write_scene(tmp_path / "gradient.tif", 0.1)
    with rasterio.open(path, "r+") as target:
        rgb = target.read()
        rgb[0] = np.arange(target.width, dtype=np.uint8)[None]
        target.write(rgb)
    return path


@pytest.mark.parametrize("threshold", [0.4, 0.5])
def test_probability_blend_precedes_class_threshold_and_confidence(tmp_path, threshold):
    prediction = predict_paths(ConflictingWindowSession(), [gradient_scene(tmp_path)], threshold)
    features = {f["properties"]["class"]: f for f in prediction["features"]}
    assert len(prediction["features"]) == 2  # One polygon per connected material, including across the window seam.
    assert set(features) == {1, 3}
    first_pixels, overlap_pixels = 128 * 172 - 400, 128 * 172
    expected_confidence = (
        (first_pixels * 0.9 + overlap_pixels * 0.4505) / (first_pixels + overlap_pixels) if threshold == 0.4 else 0.9
    )
    assert features[1]["properties"]["confidence"] == pytest.approx(expected_confidence, abs=1e-6)
    assert features[3]["properties"]["confidence"] == pytest.approx(0.799, abs=1e-6)
    first, other = shape(features[1]["geometry"]), shape(features[3]["geometry"])
    assert first.intersection(other).area == 0
    expected_area = (first_pixels + (overlap_pixels if threshold == 0.4 else 0) + 44 * 172) * 0.01
    assert metric_geometry(prediction).area == pytest.approx(expected_area, abs=1e-5)


def test_blending_has_no_output_tile_seams_or_duplicate_input_polygons(tmp_path, monkeypatch):
    import models.dinov3s_roof_type.inference as inference

    path = gradient_scene(tmp_path)
    original = predict_paths(ConflictingWindowSession(), [path], 0.4)
    monkeypatch.setattr(inference, "_OUTPUT_TILE", 128)
    tiled = predict_paths(ConflictingWindowSession(), [path, path], 0.4)
    assert len(tiled["features"]) == len(original["features"]) == 2
    assert metric_geometry(original).symmetric_difference(metric_geometry(tiled)).area < 1e-5
    for first, second in zip(original["features"], tiled["features"], strict=True):
        assert first["properties"]["class"] == second["properties"]["class"]
        assert first["properties"]["confidence"] == pytest.approx(second["properties"]["confidence"], abs=1e-6)


def test_inference_failure_cleans_temporary_raster(tmp_path, monkeypatch):
    import models.dinov3s_roof_type.inference as inference

    temporary_directory = inference.tempfile.TemporaryDirectory
    monkeypatch.setattr(
        inference.tempfile, "TemporaryDirectory", lambda prefix: temporary_directory(prefix=prefix, dir=tmp_path)
    )
    session = ConstantRoofSession()

    def fail(*args):
        raise RuntimeError("model failure")

    monkeypatch.setattr(session, "run", fail)
    with pytest.raises(RuntimeError, match="model failure"):
        predict_paths(session, [write_scene(tmp_path / "input.tif", 0.1)])
    assert not list(tmp_path.glob("roof-prediction-*"))
