"""Real tensor transfer checks with the upstream checkpoint layout and small CPU modules."""

import copy
import hashlib

import pytest
import torch
from torch import nn

from models.dinov3s_roof_type.data import Labels, RoofDataset, spatial_split
from models.dinov3s_roof_type.model import FEATURE_PREFIXES, NEW_HEAD_PREFIXES, RoofUperNet, load_feature_weights
from models.dinov3s_roof_type.training import checked_logits, fit


class SmallBackbone(nn.Module):
    embed_dim = 8

    def __init__(self):
        super().__init__()
        self.projection = nn.Conv2d(3, self.embed_dim, 1)

    def get_intermediate_layers(self, image, **kwargs):
        feature = nn.functional.avg_pool2d(self.projection(image), 2)
        return [feature] * 4


class SmallPyramid(nn.Module):
    def __init__(self):
        super().__init__()
        self.layers = nn.ModuleList(nn.Conv2d(8, 8, 1) for _ in range(4))

    def forward(self, features):
        return torch.cat([layer(feature) for layer, feature in zip(self.layers, features, strict=True)], dim=1)


def small_model():
    return RoofUperNet(SmallBackbone(), SmallPyramid(), nn.Sequential(nn.Conv2d(32, 12, 1), nn.ReLU()), 12)


def building_checkpoint(model):
    state = {}
    for key, value in model.state_dict().items():
        if key.startswith(NEW_HEAD_PREFIXES):
            value = torch.full_like(value[:3], 7)  # Old mask/boundary/distance channels, never semantic classes.
        else:
            value = torch.full_like(value, 0.25 if value.is_floating_point() else 3)
        state[f"net.{key}"] = value
    return {
        "state_dict": state,
        "hyper_parameters": {
            "seg_out_indices": [2, 5, 8, 11],
            "decoder_channels": model.head.in_channels,
            "aux_in_index": 2,
            "backbone_key": "terratorch_dinov3_vits16",
        },
    }


@pytest.mark.parametrize("lightning", [True, False])
def test_features_are_restored_and_both_classifiers_stay_fresh(tmp_path, lightning):
    model = small_model()
    before = copy.deepcopy(model.state_dict())
    payload = building_checkpoint(model)
    checkpoint = tmp_path / "building.ckpt"
    torch.save(
        payload if lightning else {key.removeprefix("net."): value for key, value in payload["state_dict"].items()},
        checkpoint,
    )
    report = load_feature_weights(model, checkpoint)
    for key, value in model.state_dict().items():
        if key.startswith(FEATURE_PREFIXES) and not key.startswith(NEW_HEAD_PREFIXES):
            assert torch.equal(value, payload["state_dict"][f"net.{key}"])
        else:
            assert torch.equal(value, before[key])
    assert model.head.out_channels == model.aux_head[-1].out_channels == 6
    assert all(not parameter.requires_grad for parameter in model.backbone.parameters())
    assert report["loaded_keys"] and report["skipped_keys"]
    assert report["checkpoint_sha256"] == hashlib.sha256(checkpoint.read_bytes()).hexdigest()
    assert all(not key.startswith(NEW_HEAD_PREFIXES) for key in report["loaded_keys"])


@pytest.mark.parametrize(
    "failure", ["missing_pyramid", "missing_decoder", "missing_auxiliary", "wrong_shape", "nan", "architecture"]
)
def test_bad_checkpoint_fails_before_changing_weights(tmp_path, failure):
    model = small_model()
    before = copy.deepcopy(model.state_dict())
    payload = building_checkpoint(model)
    key = {
        "missing_pyramid": "net.pyramid.layers.0.weight",
        "missing_decoder": "net.decoder.0.weight",
        "missing_auxiliary": "net.aux_head.0.weight",
    }.get(failure, "net.decoder.0.weight")
    if failure.startswith("missing"):
        del payload["state_dict"][key]
    elif failure == "wrong_shape":
        payload["state_dict"][key] = payload["state_dict"][key][:1]
    elif failure == "nan":
        payload["state_dict"][key].fill_(float("nan"))
    else:
        payload["hyper_parameters"]["seg_out_indices"] = [1, 4, 7, 10]
    path = tmp_path / "bad.ckpt"
    torch.save(payload, path)
    with pytest.raises(ValueError):
        load_feature_weights(model, path)
    assert all(torch.equal(value, before[key]) for key, value in model.state_dict().items())


def test_encoder_only_checkpoint_cannot_silently_initialize_decoder(tmp_path):
    model = small_model()
    path = tmp_path / "encoder.pth"
    torch.save(model.backbone.state_dict(), path)
    with pytest.raises(ValueError, match="Missing pretrained"):
        load_feature_weights(model, path)


def test_main_and_auxiliary_losses_train_while_encoder_stays_frozen(generate_toy_dataset, monkeypatch):
    monkeypatch.setenv("FAIR_FORCE_CPU", "1")
    torch.set_num_threads(2)
    torch.manual_seed(7)
    paths = sorted(generate_toy_dataset["chips"].glob("*.tif"))
    labels = Labels(generate_toy_dataset["labels"])
    info = spatial_split(paths, labels, {})
    by_name = {path.name: path for path in paths}
    train = RoofDataset([by_name[name] for name in info["train_chip_names"]], labels)
    validation = RoofDataset([by_name[name] for name in info["val_chip_names"]], labels)
    model = small_model()
    before = copy.deepcopy(model.state_dict())
    model.train()
    outputs = checked_logits(model, torch.zeros(2, 3, 16, 16))
    assert all(output.shape == (2, 6, 16, 16) for output in outputs)
    assert not model.backbone.training
    model = fit(model, train, validation, {"epochs": 2, "batch_size": 2}, info)
    assert not torch.equal(model.head.weight, before["head.weight"])
    assert not torch.equal(model.aux_head[-1].weight, before["aux_head.4.weight"])
    assert model.aux_head[-1].weight.grad.abs().sum() > 0
    assert model.roof_metadata["auxiliary_loss_weight"] == 0.4
    assert all(parameter.grad is None for parameter in model.backbone.parameters())
    assert all(torch.equal(value, before[f"backbone.{key}"]) for key, value in model.backbone.state_dict().items())
    assert checked_logits(model, torch.zeros(1, 3, 16, 16)).shape == (1, 6, 16, 16)
