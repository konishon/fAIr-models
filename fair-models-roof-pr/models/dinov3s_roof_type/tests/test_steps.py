"""Step tests for dinov3s-roof-type.

Each test runs the real @step entrypoint against toy OAM chips + multi-class roof-material
labels. Telemetry sinks (zenml/mlflow) are no-ops via models/conftest.py.
"""

from pathlib import Path
from typing import Any

import pytest

NUM_CLASSES = 6  # background + cgi, concrete, tile, thatch, other


@pytest.fixture(scope="session")
def pretrained_weights() -> str:
    """HOT building feature checkpoint; classifiers are discarded during adaptation."""
    from huggingface_hub import hf_hub_download

    from models.dinov3s_roof_type.pipeline import FEATURE_FILENAME, FEATURE_REPO

    return hf_hub_download(repo_id=FEATURE_REPO, filename=FEATURE_FILENAME)


def test_split_dataset(toy_chips: Path, toy_labels: Path, base_hyperparameters: dict[str, Any]) -> None:
    from models.dinov3s_roof_type.pipeline import split_dataset

    info = split_dataset.entrypoint(
        dataset_chips={"image": str(toy_chips)},
        dataset_labels=str(toy_labels),
        hyperparameters=base_hyperparameters,
    )
    assert info["strategy"] == "prepared_spatial_holdout"
    assert info["train_count"] > 0
    assert info["val_count"] > 0
    assert set(info["train_chip_names"]).isdisjoint(info["val_chip_names"])


def test_train_model(
    toy_chips: Path,
    toy_labels: Path,
    base_hyperparameters: dict[str, Any],
    pretrained_weights: str,
) -> None:
    from models.dinov3s_roof_type.pipeline import split_dataset, train_model

    info = split_dataset.entrypoint(
        dataset_chips={"image": str(toy_chips)},
        dataset_labels=str(toy_labels),
        hyperparameters=base_hyperparameters,
    )
    hp = {**base_hyperparameters, "epochs": 1, "batch_size": 2}
    model = train_model.entrypoint(
        dataset_chips={"image": str(toy_chips)},
        dataset_labels=str(toy_labels),
        base_model_weights=pretrained_weights,
        hyperparameters=hp,
        split_info=info,
        num_classes=NUM_CLASSES,
    )
    assert model is not None
    assert hasattr(model, "parameters")
    assert next(model.parameters()).device.type == "cpu"


def test_evaluate_model(
    toy_chips: Path,
    toy_labels: Path,
    base_hyperparameters: dict[str, Any],
    pretrained_weights: str,
) -> None:
    from models.dinov3s_roof_type.pipeline import evaluate_model, split_dataset, train_model

    info = split_dataset.entrypoint(
        dataset_chips={"image": str(toy_chips)},
        dataset_labels=str(toy_labels),
        hyperparameters=base_hyperparameters,
    )
    hp = {**base_hyperparameters, "epochs": 1, "batch_size": 2}
    model = train_model.entrypoint(
        dataset_chips={"image": str(toy_chips)},
        dataset_labels=str(toy_labels),
        base_model_weights=pretrained_weights,
        hyperparameters=hp,
        split_info=info,
        num_classes=NUM_CLASSES,
    )
    metrics = evaluate_model.entrypoint(
        trained_model=model,
        dataset_chips={"image": str(toy_chips)},
        dataset_labels=str(toy_labels),
        hyperparameters=hp,
        split_info=info,
        num_classes=NUM_CLASSES,
    )
    assert "mean_iou" in metrics
    assert 0.0 <= metrics["mean_iou"] <= 1.0
    for key, value in metrics.items():
        if value is not None:
            assert 0.0 <= value <= 1.0, f"{key}={value} outside [0, 1]"


def test_export_onnx(base_hyperparameters: dict[str, Any], pretrained_weights: str) -> None:
    import onnx

    from models.dinov3s_roof_type.pipeline import ENCODER_URL, _build_model, _download_checkpoint, export_onnx

    model = _build_model(_download_checkpoint(ENCODER_URL), NUM_CLASSES, Path(pretrained_weights))
    model.roof_metadata = {"gsd_m": 0.1, "working_crs": "EPSG:32645"}
    onnx_bytes = export_onnx.entrypoint(
        trained_model=model,
        hyperparameters=base_hyperparameters,
        num_classes=NUM_CLASSES,
    )
    assert isinstance(onnx_bytes, bytes)
    loaded = onnx.load_from_string(onnx_bytes)
    assert len(loaded.graph.input) == 1
    assert len(loaded.graph.output) == 1
    metadata = {item.key: item.value for item in loaded.metadata_props}
    assert metadata["roof.gsd_m"] == "0.1"
    assert metadata["roof.working_crs"] == '"EPSG:32645"'


def test_predict_prepares_scale_and_preprocess_rejects_whole_scene(tmp_path):
    from models.dinov3s_roof_type.pipeline import predict, preprocess

    from .test_inference import ConstantRoofSession, write_scene

    path = write_scene(tmp_path / "scene.tif", 0.2)
    session = ConstantRoofSession()
    predictions = predict(session, {"image": str(path)}, {})
    assert len(session.images) == 2
    assert predictions["features"]
    assert all(feature["properties"]["class"] == 1 for feature in predictions["features"])
    assert all(0 <= feature["properties"]["confidence"] <= 1 for feature in predictions["features"])
    import pystac

    from fair.stac.validators import validate_predictions_geojson

    item = pystac.Item.from_file(str(Path(__file__).parents[1] / "stac-item.json"))
    assert validate_predictions_geojson(predictions, item) == []
    with pytest.raises(ValueError, match="prepared 256-pixel window"):
        preprocess(path)


def test_dataset_archive_and_remote_resolution_preserve_manifest(tmp_path, monkeypatch):
    import hashlib
    import shutil
    import zipfile

    import fair.utils.data as fair_data
    from models.dinov3s_roof_type.manifest import MANIFEST_NAME
    from models.dinov3s_roof_type.pipeline import split_dataset

    from .conftest import create_toy_data

    dataset = create_toy_data(tmp_path / "dataset")
    archive = tmp_path / "dataset.zip"
    fair_data.create_dataset_archive({"image": str(dataset["chips"])}, str(dataset["labels"]), str(archive))
    payload = (dataset["chips"] / MANIFEST_NAME).read_bytes()
    with zipfile.ZipFile(archive) as source:
        assert source.read(f"chips-image/{MANIFEST_NAME}") == payload
    cache = tmp_path / "download"
    cache.mkdir()

    def list_remote(href, pattern="*"):
        return [f"s3://test/chips/{path.name}" for path in dataset["chips"].glob(pattern)]

    def resolve_remote(href, local_dir=None):
        path = cache / Path(href).name
        shutil.copy2(dataset["chips"] / path.name, path)
        return path

    monkeypatch.setattr(fair_data, "list_files", list_remote)
    monkeypatch.setattr(fair_data, "resolve_path", resolve_remote)
    info = split_dataset.entrypoint({"image": "s3://test/chips"}, str(dataset["labels"]), {})
    assert info["manifest_sha256"] == hashlib.sha256(payload).hexdigest()
    assert (cache / MANIFEST_NAME).read_bytes() == payload


def test_training_and_evaluation_recheck_split_snapshot(tmp_path):
    import hashlib
    import json

    import rasterio

    from models.dinov3s_roof_type.manifest import MANIFEST_NAME
    from models.dinov3s_roof_type.pipeline import evaluate_model, split_dataset, train_model

    from .conftest import create_toy_data

    dataset = create_toy_data(tmp_path / "dataset")
    chips, labels = {"image": str(dataset["chips"])}, str(dataset["labels"])
    info = split_dataset.entrypoint(chips, labels, {})
    path = dataset["chips"] / MANIFEST_NAME
    data = json.loads(path.read_text())
    data["source_manifest_sha256"] = "f" * 64
    payload = json.dumps(data).encode()
    path.write_bytes(payload)
    for chip_path in dataset["chips"].glob("*.tif"):
        with rasterio.open(chip_path, "r+") as target:
            target.update_tags(ROOF_MANIFEST_SHA256=hashlib.sha256(payload).hexdigest())
    with pytest.raises(ValueError, match="changed after split_dataset"):
        train_model.entrypoint(chips, labels, "unused-checkpoint", {}, info, 6)
    with pytest.raises(ValueError, match="changed after split_dataset"):
        evaluate_model.entrypoint(None, chips, labels, {}, info)


def test_build_model_restores_real_decoder_components(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import torch
    from terratorch.models.decoders.upernet_decoder import UperNetDecoder
    from terratorch.models.necks import LearnedInterpolateToPyramidal
    from terratorch.registry import BACKBONE_REGISTRY

    from models.dinov3s_roof_type.model import RoofUperNet
    from models.dinov3s_roof_type.pipeline import _build_model

    from .test_model import SmallBackbone, building_checkpoint

    torch.set_num_threads(2)
    pyramid = LearnedInterpolateToPyramidal(channel_list=[SmallBackbone.embed_dim] * 4)
    decoder = UperNetDecoder(embed_dim=list(pyramid.embedding_dim), channels=256, pool_scales=(1, 2, 3, 6))
    source = RoofUperNet(SmallBackbone(), pyramid, decoder)
    checkpoint = tmp_path / "synthetic-hot.ckpt"
    torch.save(building_checkpoint(source), checkpoint)
    encoder = tmp_path / "encoder.pth"
    encoder.write_bytes(b"mocked encoder registry: synthetic test only")
    monkeypatch.setattr(BACKBONE_REGISTRY, "build", lambda *args, **kwargs: SimpleNamespace(dinov3=SmallBackbone()))
    model = _build_model(encoder, 6, checkpoint)
    assert model.initialization_metadata["loaded_keys"]
    assert model.initialization_metadata["encoder_checkpoint_sha256"]
    outputs = model.train()(torch.zeros(2, 3, 16, 16))
    assert all(output.shape == (2, 6, 16, 16) for output in outputs)
    assert model.eval()(torch.zeros(1, 3, 16, 16)).shape == (1, 6, 16, 16)
