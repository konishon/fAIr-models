"""Deterministic toy chips and multi-class roof-material labels for the dinov3s-roof-type tests."""

import json
from pathlib import Path

import numpy as np
import pytest
import rasterio

CLASS_NAMES = ("background", "cgi", "concrete", "tile", "thatch", "other")
CHIP_PIXELS = 256


def create_toy_data(root: Path) -> dict[str, Path]:
    """Synthetic RGB strips, all six classes, shared-building zones and ignored margins."""
    from pyproj import Transformer
    from rasterio.transform import from_origin
    from shapely.geometry import box, mapping
    from shapely.ops import transform as project_geometry

    chips_dir = root / "chips"
    chips_dir.mkdir(parents=True)
    labels_dir = root / "labels"
    labels_dir.mkdir()
    from models.dinov3s_roof_type.manifest import write_manifest

    locked = {
        "version": 1,
        "source_id": "synthetic-fixture",
        "source_manifest_sha256": "0" * 64,
        "gap_m": 120,
        "working_crs": "EPSG:32645",
        "blocks": {},
        "chips": {},
    }
    features, footprints = [], []
    projection = Transformer.from_crs("EPSG:32645", "EPSG:4326", always_xy=True)
    palette = [(30, 50, 20), (220, 220, 200), (140, 120, 100), (120, 80, 30), (20, 80, 220), (180, 30, 30)]
    for index, (split, tier) in enumerate(
        (s, t) for s in ("train", "validation") for t in ("rural", "semi_urban", "urban")
    ):
        col, row = 680 + (index % 3) * 2, 6140 + (0 if split == "train" else 2)
        west, north = col * 500 + 150, row * 500 + 150 + 25.6
        transform = from_origin(west, north, 0.1, 0.1)
        pixels = np.full((3, CHIP_PIXELS, CHIP_PIXELS), 80, dtype=np.uint8)
        building_id = 1000 + index
        for value, name in enumerate(CLASS_NAMES):
            pixels[:, :, value * 40 : (value + 1) * 40] = np.asarray(palette[value])[:, None, None]
            polygon = box(west + value * 4, north - 25.6, west + (value + 1) * 4, north)
            features.append(
                {
                    "type": "Feature",
                    "properties": {
                        "class": name,
                        "material_id": value,
                        "status": "approved",
                        "building_id": building_id if value else None,
                        "zone_id": f"synthetic-{index}-{value}",
                        "reviewer_id": "synthetic-fixture",
                        "annotation_method": "manual",
                    },
                    "geometry": mapping(project_geometry(projection.transform, polygon)),
                }
            )
        with rasterio.open(
            chips_dir / f"OAM-{col}-{row}-19.tif",
            "w",
            driver="GTiff",
            width=256,
            height=256,
            count=3,
            dtype="uint8",
            crs="EPSG:32645",
            transform=transform,
            compress="deflate",
        ) as dst:
            dst.write(pixels)
            valid = np.full((256, 256), 255, dtype=np.uint8)
            valid[-1, :] = 0
            dst.write_mask(valid)
            dst.update_tags(
                ROOF_SPLIT=split,
                ROOF_BLOCK_ID=f"{col}_{row}",
                ROOF_DENSITY_ZONE=tier,
                ROOF_GAP_M="120",
                ROOF_GSD_M="0.1",
                ROOF_MANIFEST_SHA256="0" * 64,
                ROOF_SOURCE_ID="synthetic-fixture",
                ROOF_BUILDING_IDS=json.dumps([building_id]),
                ROOF_BLOCK_BOUNDS=json.dumps(
                    [col * 500 + 60, row * 500 + 60, (col + 1) * 500 - 60, (row + 1) * 500 - 60]
                ),
            )
        block = f"{col}_{row}"
        locked["blocks"][block] = {
            "split": split,
            "density_zone": tier,
            "gsd_m": 0.1,
            "bounds": [col * 500 + 60, row * 500 + 60, (col + 1) * 500 - 60, (row + 1) * 500 - 60],
        }
        locked["chips"][f"OAM-{col}-{row}-19.tif"] = {
            "block_id": block,
            "bounds": [west, north - 25.6, west + 25.6, north],
            "building_ids": [str(building_id)],
        }
        footprints.append(box(west, north - 25.6, west + 25.6, north))
    write_manifest(chips_dir, locked)
    (labels_dir / "labels.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    geometry = project_geometry(
        projection.transform,
        box(
            min(g.bounds[0] for g in footprints),
            min(g.bounds[1] for g in footprints),
            max(g.bounds[2] for g in footprints),
            max(g.bounds[3] for g in footprints),
        ),
    )
    stac_path = root / "dataset-stac-item.json"
    stac_path.write_text(
        json.dumps(
            {
                "type": "Feature",
                "stac_version": "1.1.0",
                "stac_extensions": ["https://stac-extensions.github.io/label/v1.0.1/schema.json"],
                "id": "synthetic-roof-materials",
                "geometry": mapping(geometry),
                "bbox": list(geometry.bounds),
                "properties": {
                    "datetime": "2026-12-03T00:00:00Z",
                    "description": "Synthetic wiring fixture, not observed roof materials",
                    "label:type": "vector",
                    "label:tasks": ["segmentation"],
                    "label:classes": [{"name": "class", "classes": list(CLASS_NAMES)}],
                    "label:properties": ["class"],
                    "label:description": "Six-class synthetic strips",
                    "keywords": ["building", "roof"],
                    "fair:user_id": "test",
                    "version": "1",
                    "deprecated": False,
                    "license": "CC0-1.0",
                    "providers": [{"name": "Synthetic fixture", "roles": ["producer"]}],
                },
                "assets": {
                    "chips-image": {"href": str(chips_dir), "type": "image/tiff", "roles": ["data"]},
                    "labels": {"href": str(labels_dir), "type": "application/geo+json", "roles": ["labels"]},
                },
                "links": [],
            },
            indent=2,
        )
    )
    return {"chips": chips_dir, "labels": labels_dir, "dataset_stac_item": stac_path}


@pytest.fixture(scope="session")
def generate_toy_dataset(tmp_path_factory) -> dict[str, Path]:
    return create_toy_data(tmp_path_factory.mktemp("roof-toy"))
