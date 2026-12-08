# DINOv3 roof materials (draft)

Trainable six-class roof segmentation for fAIr, using a frozen DINOv3 ViT-S/16
encoder, pretrained HOT UperNet/pyramid features, and new six-class main and
auxiliary classifiers. A building can have several material
zones, each with the same `building_id` and its own polygon and class.

This contribution is a training implementation. There are no trained roof weights,
real-data accuracy results, or public compiled ONNX asset yet. The `PENDING` model
URL is a visible release blocker, not a downloadable model.

## Labels and image grid

| ID  | Class                                          |
| --- | ---------------------------------------------- |
| 0   | background (explicitly reviewed polygons only) |
| 1   | cgi                                            |
| 2   | concrete                                       |
| 3   | tile                                           |
| 4   | thatch                                         |
| 5   | other (recognisable rare materials)            |
| 255 | ignored / unreviewed / imagery nodata          |

Supply one EPSG:4326 GeoJSON FeatureCollection. Polygons can use named `class`
(or legacy `roof_material`) and numeric `label` (or `material_id`). If several
identifiers are supplied, they must agree. Positive-area overlaps of different
classes are rejected. Unlabelled pixels remain 255, including gaps inside buildings;
footprint polygons alone do not provide material supervision.

The city-data bridge requires `status: approved`, `reviewer_id` and `building_id`
for roof zones. Native fAIr datasets without review fields remain supported; their
labels must already have been reviewed. Explicit unapproved statuses are rejected.

Input is uint8 RGB. Prepared training chips are 256 by 256 at the source's square
metric resolution, without resampling. Targets use the matching grid and nodata
mask. HOT RGB normalization and class order are shared by training and inference.
For ordinary untagged fAIr chips, images and polygon targets are resized together
to 256 by 256; target rasterization preserves discrete classes. Untagged training
chips must share a north-up metric CRS and one square effective resolution after
resizing. Prepare geographic or mixed-resolution training imagery on one grid first.

## Prepared city data

The existing city preparation workflow produces a spatial package containing
`spatial_manifest.csv`, `building_assignments.csv`, `report.json` and per-split
`imagery/*.vrt` areas. Those areas are larger than model inputs. After human review
and label export, make model chips by running the `prepare_chips` module from the
repository root, giving it the spatial package, the approved train/validation labels
GeoJSON and a new output directory.

The output contains `chips/`, `labels.geojson` and `split_info.json`.
The imagery asset includes `chips/roof_manifest.json`; retain it with the TIFFs
and any mask sidecars when copying or registering the dataset. Existing output
paths are never overwritten. Partial edge chips are omitted. Only tiles intersecting
supervision are read; all-ignore tiles are omitted. The bridge requires reviewed
coverage in urban, semi_urban and rural areas in both training and validation.
It checks that each roof zone lies in the region assigned to its building ID, and
rejects final-test/excluded building IDs or background labels outside the allocated
training/validation regions. Each density tier must contain reviewed roof-material
pixels; background alone does not satisfy coverage. Keep final test imagery and
labels outside the training dataset.

Chip tags retain the locked JSON manifest hash, source ID, block, density tier,
native GSD, spatial gap and building IDs. The JSON records each chip's bounds and
allocation, with hashes of the source CSV manifest and building assignments.
Splitting verifies the actual saved file hash and compares every chip's tags,
bounds and CRS with its record. Missing records/files, altered assignments, stripped
tags, and unexpected or missing chips fail instead of triggering a new allocation.
Training and evaluation recheck the split-stage snapshot before proceeding.
Prepared assignments remain unchanged by UI split ratio/seed. Separation and
building-group checks still apply, and test chips are rejected. ZIP packaging and
remote imagery resolution retain the manifest; there are no original absolute
paths needed to verify a relocated dataset. Existing tag-only datasets must be
regenerated. These checks assume the saved reference manifest is trusted; they
are consistency checks, not a cryptographic signature from a separate authority.
The city preparation workflow is maintained separately from this model contribution;
its files are not required inside the model container once chips are prepared.

For untagged native fAIr imagery, the fallback allocates whole 500 m geographic
blocks with a 120 m gap, using `split_seed` and `val_ratio`. Crossing chips are
excluded, and insufficient separated blocks raise an error. The fallback has no
building inventory for density stratification; use prepared chips when that is
required. OAM filenames are accepted; filenames never determine geographic splits.

## Training and export

The public fAIr entrypoints remain `training_pipeline` and `inference_pipeline`.
Register the STAC model and a dataset with image chips and the single labels file
using the usual fAIr workflow, after resolving the release blockers below.

Initialization follows the [pinned upstream HOT network](https://github.com/kshitijrajsharma/dinov3-hot-ablation/blob/dee030eec385aca489be152eea2a96ddf255a2ef/src/dinov3_hot/model.py).
The STAC `checkpoint` asset supplies `dinov3s_upernet_hot.ckpt`; the separate
`encoder` asset supplies frozen DINOv3 ViT-S/16 weights. Initialization restores
all compatible pyramid, UperNet decoder and auxiliary feature tensors, including
BatchNorm state. Main `head.*` and auxiliary `aux_head.4.*` classifier tensors
are discarded before loading, even if a supplied classifier happens to have six
channels. Both final classifiers start fresh with six semantic outputs.

The loader accepts the upstream Lightning `state_dict` with `net.` prefixes or
a raw network state dictionary. Recorded backbone, feature indices, decoder width
and auxiliary feature index must match when supplied. Missing, non-finite or
shape-incompatible feature tensors fail before any features are loaded; an
encoder-only checkpoint cannot silently initialize a random decoder. Checkpoints
are read with PyTorch's restricted `weights_only=True` loader. Initialization
records loaded/skipped keys and encoder/feature checkpoint SHA-256 hashes in
training and ONNX metadata.

The float32 baseline uses AdamW, train-only capped inverse-frequency class weights,
weighted cross entropy with ignore index 255, shared rotations/flips, decoder LR
5e-5 and new-classifier LR 1e-3 for both final heads. The auxiliary semantic
objective has default weight 0.4 (`auxiliary_loss_weight`); CE and optional Dice
share the same class weights and ignored pixels in both heads. Validation and
export return only the main six-channel logits. Optional Dice loss also excludes ignored pixels. Defaults
are 30 maximum epochs, batch size 4 and early stopping patience 5. Singleton
batches use frozen BatchNorm statistics. The encoder remains frozen in evaluation
mode, and the best validation checkpoint is restored before export.

Validation reports per-class IoU and pixel support. `mean_iou` averages the five
roof classes only and is undefined unless all five have ground truth. When some
classes are absent, `supported_roof_miou` is reported separately and used for model
selection on that fixed supported class set. Background never determines selection.
Non-finite logits fail before loss or metric computation. There is no binary
fallback metric and no tuning on final test data.

ONNX export returns self-contained bytes, attaches class order, normalization,
input size, GSD, working CRS and training metadata, runs the ONNX checker, and
compares logits against PyTorch with ONNX Runtime. Export and inference require
recorded `roof.gsd_m` and `roof.working_crs`; old models without these must be
re-exported from a known training grid. Scale is never inferred from a new input.

Use `predict` for source GeoTIFFs of arbitrary size or resolution. It reads the
packaged training grid and lazily reprojects/resamples RGB with bilinear
interpolation. Validity uses a separate nearest-neighbor warp, including internal
masks, alpha and nodata. The working grid is north-up and anchored to multiples of
the training GSD in the recorded metric CRS. Inputs with missing georeferencing,
invalid transforms or non-uint8 RGB are rejected.

Inference reads 256-pixel windows with a 128-pixel stride at that GSD and pads
partial edges. Inputs share one scene grid; overlapping source imagery uses the
first valid pixel in sorted filename order. All valid window probabilities are
summed and normalized by their contribution count before class selection and
thresholding. Invalid/padded pixels contribute no weight. A full source raster is
never shrunk to one model window.

Blending uses bounded output chunks, including every overlapping window needed
at each chunk edge. A compressed temporary class/confidence raster supports one
polygonization across the scene, avoiding window seams and duplicate overlap
polygons. Temporary files are removed on success or failure. Each polygon's
`confidence` is the mean blended probability for its predicted material over its
classified pixels, with holes excluded. This score is not a calibrated probability
of correctness. The low-level STAC `preprocess` function only accepts
already prepared 256-pixel windows; callers using it directly own the grid
preparation. Output remains EPSG:4326 material Polygon features with integer
`class`, string `label` and numeric `confidence` in [0, 1].

The synthetic same-scene test supplies 10 cm and 20 cm source rasters to a 10 cm
model grid and checks identical valid polygon coverage, including a masked hole
and partial edge windows. Its projection round-trip area tolerance is 1e-5 m²
for those aligned synthetic boundaries; it is not a real-model accuracy guarantee.
Resampling coarse imagery cannot recover missing material detail.

The shared integration test runs in the Docker `test` target: build that target
from the repository root with the model's Dockerfile, then run pytest on the model's
`tests/` directory and on the shared `models/test_integration.py` with
`--model-dir` pointing at this model. That test needs a working local ZenML server
inside the test container and downloads the pretrained DINOv3 checkpoint. Synthetic
fixtures provide all six classes, mixed roofs, nodata, ignored margins and all three
density tiers. They test wiring; their scores are not roof-material accuracy results.
The dependency-light core tests can also run with PyTorch, rasterio, pyproj,
Shapely 2, SciPy and pytest, using the model's `tests/` files for training core,
inference, manifest and model.

## Release blockers and limitations

Before merging: obtain reviewed real labels, train and evaluate on the frozen
spatial protocol, run the complete pinned Docker/DINOv3/ONNX/fAIr integration suite,
verify imagery and weights redistribution rights, and publish a real ONNX URL.
Synthetic transfer tests verify checkpoint layout, restored features, fresh heads
and auxiliary gradients. They do not establish compatibility of a downloaded
production HOT checkpoint with the pinned Docker environment; that run remains
required before release.
The native GSD must be recorded with results; no accuracy across resolutions or
cities is claimed. Large scenes require temporary disk space for the compressed
class/confidence grid; GPU/RAM usage does not require a city-wide probability array.

Repository code follows the repository license. DINOv3 weights and derivatives
have their own [DINOv3 license terms](https://github.com/facebookresearch/dinov3/blob/main/LICENSE.md).
The STAC draft uses `license: other` and links those terms rather than asserting
CC-BY permission. The current fAIr license allowlist rejects `other`; maintainer
agreement on how to represent these weights is required before registration/merge.
This contribution does not change the platform's license policy.
