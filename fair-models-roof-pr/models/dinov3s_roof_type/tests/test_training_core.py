"""Offline regression checks on real PyTorch tensors and georeferenced RGB chips."""

import copy
import json

import numpy as np
import pytest
import rasterio
import torch
from torch import nn

from models.dinov3s_roof_type.data import Labels, RoofDataset, spatial_split
from models.dinov3s_roof_type.training import checked_logits, confusion, fit, masked_loss, metrics_from_confusion


@pytest.fixture
def generate_toy_dataset(tmp_path):
    from .conftest import create_toy_data

    return create_toy_data(tmp_path)


def paths_and_labels(generate_toy_dataset):
    root = generate_toy_dataset
    return sorted(root["chips"].glob("*.tif")), Labels(root["labels"])


def test_mixed_roof_ids_background_ignore_and_nodata_survive(generate_toy_dataset):
    paths, labels = paths_and_labels(generate_toy_dataset)
    with rasterio.open(paths[0]) as source:
        target = labels.mask(source)
    assert set(np.unique(target)) == {0, 1, 2, 3, 4, 5, 255}
    assert np.all(target[-1] == 255)
    assert np.all(target[:, 240:] == 255)
    assert np.all(target[:-1, 40:80] == 1)
    assert np.all(target[:-1, 80:120] == 2)


def test_prepared_splits_do_not_change_with_ui_ratio_and_reject_test(generate_toy_dataset):
    paths, labels = paths_and_labels(generate_toy_dataset)
    first = spatial_split(paths, labels, {"val_ratio": 0.1, "split_seed": 42})
    second = spatial_split(paths, labels, {"val_ratio": 0.9, "split_seed": 99})
    assert first["train_chip_names"] == second["train_chip_names"]
    assert first["val_chip_names"] == second["val_chip_names"]
    with rasterio.open(paths[0], "r+") as source:
        source.update_tags(ROOF_SPLIT="test")
    with pytest.raises(ValueError, match="Final test"):
        spatial_split(paths, labels, {})


def test_shared_building_is_rejected_across_spatial_sets(generate_toy_dataset):
    paths, labels = paths_and_labels(generate_toy_dataset)
    for path in paths:
        with rasterio.open(path, "r+") as source:
            source.update_tags(ROOF_BUILDING_IDS='["same-physical-building"]')
    with pytest.raises(ValueError, match="building/material"):
        spatial_split(paths, labels, {})


def test_missing_class_metrics_are_null_and_ignore_cannot_inflate_scores():
    target = torch.tensor([[1, 1, 255, 0]])
    pred = torch.tensor([[1, 0, 5, 0]])
    report = metrics_from_confusion(confusion(pred, target))
    assert report["class_support_pixels"] == [1, 2, 0, 0, 0, 0]
    assert report["metrics"]["iou_cgi"] == 0.5
    assert report["metrics"]["mean_iou"] is None
    assert report["metrics"]["supported_roof_miou"] == 0.5
    assert report["metrics"]["iou_other"] is None


def test_ignore_pixels_have_no_ce_or_dice_gradient():
    logits = torch.zeros(1, 6, 1, 2, requires_grad=True)
    target = torch.tensor([[[2, 255]]])
    loss = masked_loss(logits, target, torch.ones(6), dice_weight=0.5)
    loss.backward()
    assert logits.grad[..., 1].count_nonzero() == 0
    assert logits.grad[..., 0].count_nonzero() > 0
    with pytest.raises(ValueError, match="all-ignore"):
        masked_loss(logits, torch.full_like(target, 255), torch.ones(6))


class SmallRoofNet(nn.Module):
    def __init__(self):
        super().__init__()
        self.decoder = nn.Sequential(nn.Conv2d(3, 8, 1), nn.ReLU())
        self.head = nn.Conv2d(8, 6, 1)

    def forward(self, image):
        return self.head(self.decoder(image))


def test_real_optimizer_validation_and_best_checkpoint(generate_toy_dataset, monkeypatch):
    monkeypatch.setenv("FAIR_FORCE_CPU", "1")
    torch.set_num_threads(2)
    paths, labels = paths_and_labels(generate_toy_dataset)
    info = spatial_split(paths, labels, {})
    by_name = {path.name: path for path in paths}
    train = RoofDataset([by_name[name] for name in info["train_chip_names"]], labels)
    validation = RoofDataset([by_name[name] for name in info["val_chip_names"]], labels)
    model = SmallRoofNet()
    before = copy.deepcopy(model.state_dict())
    history = []
    trained = fit(
        model,
        train,
        validation,
        {"epochs": 3, "batch_size": 2, "augment": False},
        info,
        on_epoch=lambda epoch, values: history.append(values),
    )
    assert history and all(np.isfinite(row["train_loss"]) for row in history)
    assert trained.roof_metadata["selection_metric"] == "mean_iou"
    assert trained.roof_metadata["selection_class_ids"] == [1, 2, 3, 4, 5]
    assert trained.roof_metadata["gsd_m"] == 0.1
    assert trained.roof_metadata["working_crs"] == "EPSG:32645"
    assert any(not torch.equal(before[key], value) for key, value in trained.state_dict().items())
    assert next(trained.parameters()).device.type == "cpu"
    json.dumps(trained.roof_metadata, allow_nan=False)


def test_unreviewed_labels_and_contradictory_ids_fail(generate_toy_dataset):
    path = generate_toy_dataset["labels"] / "labels.geojson"
    data = json.loads(path.read_text())
    data["features"][0]["properties"]["status"] = "suggested"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="approved"):
        Labels(path)
    data["features"][0]["properties"].update(status="approved", material_id=5)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="contradictory"):
        Labels(path)


def test_untagged_fair_chips_use_geographic_blocks(generate_toy_dataset, tmp_path):
    paths, labels = paths_and_labels(generate_toy_dataset)
    untagged = tmp_path / "untagged"
    untagged.mkdir()
    for path in paths:
        with rasterio.open(path) as source, rasterio.open(untagged / path.name, "w", **source.profile) as target:
            target.write(source.read())
    paths = sorted(untagged.glob("*.tif"))
    first = spatial_split(paths, labels, {"split_seed": 12})
    assert first == spatial_split(paths[::-1], labels, {"split_seed": 12})
    assert first["strategy"] == "geographic_blocks"
    assert set(first["train_chip_names"]).isdisjoint(first["val_chip_names"])
    with pytest.raises(ValueError, match="at least two"):
        spatial_split(paths[:1], labels, {})


@pytest.fixture
def spatial_package(generate_toy_dataset, tmp_path):
    import csv

    from rasterio.shutil import copy as copy_raster

    package = tmp_path / "spatial"
    package.mkdir()
    rows, assignments = [], []
    for path in generate_toy_dataset["chips"].glob("*.tif"):
        with rasterio.open(path) as source:
            tags = source.tags()
        split, block = tags["ROOF_SPLIT"], tags["ROOF_BLOCK_ID"]
        directory = package / split / "imagery"
        directory.mkdir(parents=True, exist_ok=True)
        copy_raster(path, directory / f"{block}.vrt", driver="VRT")
        rows.append({"split": split, "block_id": block, "density_zone": tags["ROOF_DENSITY_ZONE"]})
        assignments.append(
            {"split": split, "block_id": block, "building_id": str(json.loads(tags["ROOF_BUILDING_IDS"])[0])}
        )
    for name, values in (("spatial_manifest.csv", rows), ("building_assignments.csv", assignments)):
        with (package / name).open("w") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(values[0]))
            writer.writeheader()
            writer.writerows(values)
    (package / "report.json").write_text(
        json.dumps({"inset_per_side_m": 60, "seed": 42, "imagery_sha256": "synthetic"})
    )
    return package


def test_prepared_package_to_native_training_chips(spatial_package, generate_toy_dataset, tmp_path):
    from models.dinov3s_roof_type.prepare_chips import prepare

    package = spatial_package
    output = tmp_path / "training"
    info = prepare(package, generate_toy_dataset["labels"], output)
    assert info["train_count"] == info["val_count"] == 3
    assert info["gsd_m"] == 0.1
    with rasterio.open(next((output / "chips").glob("*.tif"))) as source:
        assert source.shape == (256, 256)
        assert source.read_masks(1)[-1].sum() == 0
    with pytest.raises(FileExistsError):
        prepare(package, generate_toy_dataset["labels"], output)


@pytest.mark.parametrize("kind", ["misplaced_roof", "outside_background", "background_only_tier"])
def test_chip_preparation_rejects_wrong_geography_and_missing_roofs(
    kind, spatial_package, generate_toy_dataset, tmp_path
):
    from shapely.affinity import translate
    from shapely.geometry import mapping, shape

    from models.dinov3s_roof_type.prepare_chips import prepare

    path = generate_toy_dataset["labels"] / "labels.geojson"
    data = json.loads(path.read_text())
    if kind == "misplaced_roof":
        feature = next(f for f in data["features"] if f["properties"]["material_id"] == 1)
        feature["geometry"] = mapping(translate(shape(feature["geometry"]), xoff=0.001))
    elif kind == "outside_background":
        feature = copy.deepcopy(data["features"][0])
        feature["geometry"] = mapping(translate(shape(feature["geometry"]), xoff=0.1))
        data["features"].append(feature)
    else:
        building = next(f["properties"]["building_id"] for f in data["features"] if f["properties"]["material_id"] == 1)
        data["features"] = [f for f in data["features"] if f["properties"]["building_id"] != building]
    path.write_text(json.dumps(data))
    output = tmp_path / "rejected"
    with pytest.raises(ValueError, match=r"allocated|background|roof-material"):
        prepare(spatial_package, path, output)
    assert not output.exists()
    assert not list(tmp_path.glob(".roof-chips-*"))


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_validation_logits_are_rejected(bad_value):
    class BrokenRoofNet(nn.Module):
        def forward(self, image):
            return torch.full((image.shape[0], 6, *image.shape[2:]), bad_value)

    with pytest.raises(ValueError, match="finite"):
        checked_logits(BrokenRoofNet(), torch.zeros(1, 3, 2, 2))
