"""Prepared assignments must agree with a portable saved record, not just each other."""

import json
import shutil

import pytest
import rasterio

from models.dinov3s_roof_type.data import Labels, spatial_split
from models.dinov3s_roof_type.manifest import MANIFEST_NAME


@pytest.fixture
def dataset(tmp_path):
    from .conftest import create_toy_data

    return create_toy_data(tmp_path)


def split(dataset, paths=None):
    if paths is None:
        paths = sorted(dataset["chips"].glob("*.tif"))
    return spatial_split(paths, Labels(dataset["labels"]), {})


def test_swapped_assignments_with_original_hash_are_rejected(dataset):
    for path in dataset["chips"].glob("*.tif"):
        with rasterio.open(path, "r+") as source:
            source.update_tags(ROOF_SPLIT="validation" if source.tags()["ROOF_SPLIT"] == "train" else "train")
    with pytest.raises(ValueError, match="locked manifest"):
        split(dataset)


@pytest.mark.parametrize(
    "key,value",
    [
        ("ROOF_SOURCE_ID", "another-source"),
        ("ROOF_BLOCK_ID", "999_999"),
        ("ROOF_DENSITY_ZONE", "unknown"),
        ("ROOF_BUILDING_IDS", "[]"),
        ("ROOF_GSD_M", "0.2"),
        ("ROOF_GAP_M", "1"),
        ("ROOF_BLOCK_BOUNDS", "[0,0,1,1]"),
    ],
)
def test_changed_metadata_is_rejected(dataset, key, value):
    path = next(dataset["chips"].glob("*.tif"))
    with rasterio.open(path, "r+") as source:
        source.update_tags(**{key: value})
    with pytest.raises(ValueError, match="locked manifest"):
        split(dataset)


def test_shifted_chip_transform_is_rejected(dataset):
    path = next(dataset["chips"].glob("*.tif"))
    with rasterio.open(path, "r+") as source:
        source.transform = rasterio.Affine.translation(0.1, 0) * source.transform
    with pytest.raises(ValueError, match="locked manifest"):
        split(dataset)


def test_manifest_edit_without_matching_hash_is_rejected(dataset):
    path = dataset["chips"] / MANIFEST_NAME
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match=r"hash.*locked manifest"):
        split(dataset)


def test_missing_manifest_cannot_fall_back_to_geographic_allocation(dataset):
    (dataset["chips"] / MANIFEST_NAME).unlink()
    with pytest.raises(ValueError, match="saved locked manifest"):
        split(dataset)


def test_removed_tags_with_manifest_present_are_rejected(dataset):
    path = next(dataset["chips"].glob("*.tif"))
    with rasterio.open(path) as source:
        pixels, profile = source.read(), source.profile
    with rasterio.open(path, "w", **profile) as target:
        target.write(pixels)
    with pytest.raises(ValueError, match="locked manifest"):
        split(dataset)


def test_missing_dataset_chip_is_rejected(dataset):
    paths = sorted(dataset["chips"].glob("*.tif"))
    with pytest.raises(ValueError, match="Missing/unexpected chips"):
        split(dataset, paths[:-1])


def test_dataset_can_move_without_original_source_paths(dataset, tmp_path):
    original = split(dataset)
    relocated = tmp_path / "relocated"
    shutil.copytree(dataset["chips"], relocated)
    shutil.rmtree(dataset["chips"])
    dataset["chips"] = relocated
    assert split(dataset) == original
    assert original["manifest_sha256"]
    assert json.loads((relocated / MANIFEST_NAME).read_text())["version"] == 1
