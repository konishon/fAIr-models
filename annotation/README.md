# Reusable roof-data preparation

Prepare any local GeoTIFF/building-footprint pair without editing city-specific
paths. Source files are preserved. Each run requires a new output directory.

## Janakpur example

From the project root, substitute your actual filenames:

```bash
rtk python3 annotation/prepare_data.py \
  --imagery "data/janakpur/imagery.tif" \
  --footprints "data/janakpur/buildings.geojson" \
  --output "data/janakpur/prepared-v001" \
  --name Janakpur
```

You can also invoke the script by absolute path from another working directory.

## Inputs and useful options

- Imagery must contain uint8 RGB. RGB bands are detected from color interpretation;
  use `--rgb-bands 1 2 3` when band order is not declared. RGBA is supported: alpha
  remains validity information, not a fourth model input. For uint16/float imagery,
  first document and prepare a consistent uint8 conversion.
- Raster CRS and geotransform must be known. North-up projected metre imagery
  is retained. Geographic/non-metre imagery is prepared in local UTM; rotated
  imagery is rectified. `--metric-crs EPSG:32645` can request another appropriate
  projected metre CRS. Distances/densities use the working projection.
- Footprints may be Polygon or MultiPolygon, with holes. CRS-less standard
  GeoJSON uses EPSG:4326 longitude/latitude; legacy declared CRS is honored.
  For projected coordinates without correct metadata, specify
  `--footprints-crs EPSG:32645`. Missing raster CRS is never guessed.
- Use `--id-field building_uid` for a different source ID property. Otherwise,
  `building_id`, `build_id`, `id`, then GeoJSON Feature IDs are checked. Unique
  numeric IDs are preserved. String IDs map to internal integers through
  `building_id_map.json`. If no IDs exist, integers follow source feature order.
  Missing/duplicate values in a selected ID field are errors. IDs are local to
  each package; include location/source identity when merging municipalities.
- Footprints outside the imagery rectangle are recorded and excluded from the
  working inventory. Intersecting geometry is retained, not clipped into partial
  building labels. Invalid geometry becomes a repair proposal or quarantine.

Defaults: **500 m blocks, 120 m gaps, seed 42, approximate 70/15/15 splits**.
Override with `--block-size-m 300 --separation-gap-m 120 --seed 42`, using a new
output folder. Density tertiles are computed from the new input, not copied from
Tokha. Every split must contain rural, semi-urban and urban density tiers.
Insufficient density variety or independent holdout support causes a clear error;
the tool does not invent classes or reuse training buildings in test.

The pilot is generated **after** spatial allocation, from training only. Context
size is capped to the available pixel window for coarser imagery. All material
zones of one building inherit one split; mixed roofs keep separate zone labels.

For another run of previously inspected imagery, add
`--prior-pilot /path/to/previous/pilot_v001/crop_manifest.json` to retain those
areas in training. The source image, working grid and block scheme must match.
This protects pilot exposure, not arbitrary labels outside that manifest:
preserve existing annotation masters and other exposure history when revising
a dataset. A new output folder does not reset an inspected test set.

## Outputs

The command runs audit, a full raster read, geometry checks, workspace creation,
density-stratified spatial splitting and pilot preparation. Detailed output is in
`preparation.log`; `preparation_status.json` records completed stages/errors.

| Path                                    | Contents                                                                     |
| --------------------------------------- | ---------------------------------------------------------------------------- |
| `source_manifest.json`                  | Original input hashes and working image reference                            |
| `resolved_config.yaml`                  | Resolved preparation paths, CRS, IDs, bands and split settings               |
| `data_audit.json`                       | Raster/vector inventory and unresolved review requirements                   |
| `building_id_map.json`                  | Internal ID, source ID, feature index and extent status                      |
| `source_rgb.vrt`, optional metric VRTs  | Working RGB and retained validity masks                                      |
| `footprints.gpkg`, `footprints.geojson` | Working geometry with building IDs                                           |
| `alignment/`                            | Up to 40 initial alignment previews and pending review CSV                   |
| `geography_v001/`                       | Candidate geometry, repairs, duplicate aliases, quarantines and overlaps     |
| `roof_annotations.gpkg`                 | Buildings and empty material/background/uncertainty layers                   |
| `coverage_v001/`                        | Complete raster read report and coverage clues                               |
| `density_splits_v001/`                  | Current zoning, GIS/GeoJSON inventories, manifests, maps and image-area VRTs |
| `pilot_v001/`                           | Up to 100 training-only previews, window manifest and review queue           |

Use `density_splits_v001` for the final allocation. The unstratified draft in
`geography_v001` is only an intermediate geometry-preparation artifact.
Image-area VRTs reference originals and supporting VRTs: keep those files in place.
They are not 256-pixel model inputs. Generate chips inside the allocated windows
after selecting training GSD; keep test imagery/references outside model tuning.

Preparation ends in `prepared_pending_human_review`. It does not assign roof
materials, approve repairs, train a model or create independent reference labels.
Density tiers are relative to the mapped input, not official settlement classes.
Coverage diagnostics do not replace human-validity review. Failed runs retain
partial outputs for inspection; correct the inputs/settings and use a new output
folder. Existing packages are never replaced by a `--force` option.

## Environment and tests

Use Python with GDAL's `osgeo`, NumPy, Pillow, PyYAML and Matplotlib. System
`python3` in this workspace already has these. PyTorch/ZenML/model weights are
not required. Existing Tokha stage scripts retain their default paths; the
generic entry point above passes the new workspace through every shared stage.

```bash
rtk python3 annotation/prepare_data.py --help
rtk python3 -m unittest discover -s annotation -p 'test_*.py'
```

Integration tests cover another UTM zone, string IDs, Polygon/MultiPolygon inputs,
custom block/gap sizes, external working directories, alpha-mask reprojection,
prior-pilot protection, insufficient density support and overwrite protection.

## Annotation assistance and human review

See [the local annotation workflow](ANNOTATION_WORKFLOW.md) for reviewed crop
locking, EdgeTAM/manual QGIS handoff, per-annotator GeoPackages, revision-aware
approval, reviewed merging and pilot timing reports. These tools preserve pending
human review; they do not create material ground truth automatically.


### Custom roof-material labeling

Open **`/label`** (or `/`) on the review service to start the standalone labeling
workflow. Human approval is a separate page at **`/review`**. No auto-labeller setup
or model download is needed. The service must be started with `--workspace`,
`--imagery`, `--spatial-package`, `--crops` and `--prelabels-dir`.

For the existing Tailscale setup, use
`https://naxa-c1.tail34200c.ts.net:8445/label` for labeling and
`https://naxa-c1.tail34200c.ts.net:8445/review` for review. The page calls its own
service and uses imagery tiles on the same hostname at HTTPS port 8443 (localhost
HTTP port 8772 during local use). `label.html` contains the imagery URL setting.
Restart the review service after updating its Python files.

Each assigned building starts as an unclassified footprint. Select a zone and
use **1–5** or the material buttons to classify it. Drag with **Straight cut**
to divide the selected zone; for an exception, choose **Draw polygon**, choose its
material, click vertices, then **Finish polygon**. Exceptions are clipped to the
building and subtract from existing zones. Yellow outlines indicate selection.
**Undo** (Ctrl/Cmd+Z) restores edits. **Skip**, Previous and Next preserve partial
work in IndexedDB, scoped to the service and building. Reopening restores drafts.
Download GeoJSON to keep an independent copy with `building_id` and `roof:material`.

**Save for review** requires every piece to have a material and the server to
validate the partition. It writes `annotator_complete` zones, with no reviewer or
approval, and advances after acknowledgement. Errors retain the draft for retry;
identical submissions are idempotent. Replacement of pending zones is atomic.
Buildings with approved, rejected or needs-review zones are read-only. Manual
editing is permitted only on assigned training/validation buildings; model hints
are never loaded in guided mode. The ordinary labeller/import behavior is unchanged.

Geometry uses EPSG:32645, a one-micrometre precision grid and an area tolerance of
`max(0.0001 m², footprint area × 1e-8)` for overlap, outside area and coverage.
Holes and multipart geometry remain polygons; complex cuts use Shapely. New zones
that overlap a live neighbouring annotation are refused: reconcile the footprints
before retrying rather than silently trimming a completed building.

Verification: `.annot-env/bin/python -m pytest annotation -q` from this workspace,
and `node --test annotation/test_label_ui.mjs mapswipe-locate-tutorials/tests/cut-tools.test.mjs`.
The guided JS tests exercise navigation, draft recovery, undo, failed saves/retry
and protection through a DOM/map harness. They do not replace visual browser QA.


Uncertainty and resuming: choose an uncertainty/skip reason before **Keep draft & skip**.
Reasons cover unclear imagery, shadow/obstruction, footprint misalignment, uncertain
material, mixed roofs needing inspection, and returning later. A reason blocks
**Save for review** until resolved and cleared; it never replaces a material with
`other`. Reasons are browser-local draft metadata, included in downloaded GeoJSON
as `uncertainty_reason` with `annotation_status: uncertain_draft`. They are not sent
to the review queue. Download uncertain drafts before clearing browser storage.

Unclassified zones use orange fill/dashed outlines, with a count and **Select
unfinished zone** to cycle through them. Yellow remains the selected-zone outline.
The editor remembers the last building across reopening, and searches for another
unfinished local draft when that building was already submitted. Completion is
recorded only after server acknowledgement. Existing browser drafts remain readable.


For a uniform roof, press **1–5** for its material and **Enter** to **Save & next**.
The last building shows **Save for review**. Neither action approves annotations;
advancement and the session submission count require server acknowledgement.
A separate save indicator distinguishes new buildings, restored/local drafts,
browser save failures, submission failures, and waiting for human review.

Use **Show zones (O)** to inspect the unobstructed imagery, **Zone fill** to adjust
fill opacity without hiding outlines, and **Fit building (F)** to restore the
building view. Hiding overlays disables material/geometry editing until they are
shown again. View controls do not change geometry or materials. Keyboard shortcuts
leave focused form controls and links to their normal behavior.


### Returning a building for correction

In **`/review`**, mark the zone checkboxes identifying the problem areas, enter a
correction reason, and choose **Return marked zones for correction** under your
reviewer ID. This explicitly withdraws approval for the whole building and sets
its zones to `needs_review` in one transaction. The marked zones and feedback are
stored in the existing `review_notes` field; no GeoPackage migration is required.

Returned buildings appear first in the annotator queue. The editor displays the
reviewer's feedback and marks affected zones with magenta dashed outlines. A new
review request supersedes old browser drafts; drafts created against the current
request can be resumed. Only an explicit reviewer return unlocks editing: ordinary
approved, rejected, or needs-review annotations remain protected.

Resubmission validates the complete building and checks the correction revision
again inside the replacement transaction. A stale request cannot overwrite newer
review decisions. Corrected zones return as `annotator_complete` with no approver,
retain the previous feedback for the next reviewer, and require fresh human
approval. Correction marking currently uses whole zones rather than drawn subareas.

When returned legacy imports leave gaps in the footprint, those gaps reopen as
unclassified pieces; existing zone materials are preserved. Classify the gaps
before resubmitting the complete building.


### Material reference guide

Expand **Material reference guide** in `/label`, then **Load / refresh examples**.
The guide shows up to three local buildings per material, with their building IDs
and reviewer names. Roof images have no label tint; white lines identify the
footprint. Loading or refreshing examples never changes the active annotation.

Eligible references must be manual, human-approved training annotations from the
current source image, with one material covering the entire footprint. Model-made,
mixed, incomplete, returned, validation, and test annotations are excluded.
Classes without an eligible example show an explicit empty state. Reference image
requests recheck eligibility so withdrawn approvals cannot remain available as
reference images. Refresh the guide after review decisions; if an image or service
is unavailable, labeling and draft recovery remain available.


Queue recovery: **Reconnect** and successful submissions refresh the assigned queue,
prioritize explicit correction returns, and resume unfinished work. The server
identifies complete manual submissions and protected buildings; completion does
not depend solely on this browser's saved flags. If nothing remains to annotate,
the editor displays **All buildings are submitted or protected**, with human
review still separate. Unsent local edits remain unfinished work.

Navigation commits the building ID, footprint and draft together only after the
target request and browser storage operations succeed. Failed loads, draft reads
or progress writes preserve the active building and its undo history. Retrying or
downloading GeoJSON keeps the draft associated with the correct building ID.


### Draft backup and restore

**Back up all drafts** downloads a JSON backup of browser drafts for this labeling
service, including the active in-memory edits, material zones, uncertainty reasons,
and correction versions. Undo history is excluded. This is separate from the
single-building GeoJSON download. Backups can still include current edits when
browser writes fail, provided the existing draft store can be read.

Use **Restore drafts** on the same service URL and imagery URL. Restore checks the
file format, material values, building IDs, current plan, server-side draft geometry,
protection status, and correction versions. It keeps existing browser drafts,
including saves made while import is running. Reviewed and superseded correction
drafts are skipped. Restored buildings remain unsubmitted drafts; no approval or
review status changes. Browser undo starts fresh after restoration.

All eligible incoming drafts are validated before writes begin. Writes preserve
existing records one building at a time; if storage fails mid-restore, the editor
reports how many drafts were restored and keeps them available. Retry the same
backup to restore the remaining drafts without overwriting successful imports.


### Touch, pen and drawing recovery

Straight cuts accept mouse, touch and pen pointer gestures. Drag through the
selected zone and release; a yellow preview shows the cut. Pointer capture keeps
the release attached to the gesture outside the map. Very short drags do not cut.
Escape, interrupted gestures, lost pointer capture, switching tools, and hiding
zones cancel the pending cut without changing geometry.

While **Straight cut** is selected, map dragging and touch zoom are disabled so
that the gesture edits the selected zone. Switch to **Select zone** to pan or
pinch-zoom again. Reviewed buildings remain read-only.

Drawn polygons show vertex dots and a vertex count. **Undo last point** or
**Backspace** removes just the newest vertex; **Escape** cancels the sketch.
**Finish polygon** requires at least three vertices. Undo for committed roof edits
remains separate from these unfinished sketch controls.


### Building queue navigator

Expand **Building queue** to inspect all assigned buildings, status counts, and
saved skip reasons. Filter by unfinished, uncertain/skipped, returned for
correction, waiting for review, or protected/reviewed work. Select a building to
jump to it; the current committed draft is persisted first. Returned and protected
states come from the review service, while uncertainty and unsent changes come
from this browser's drafts. **Refresh queue** checks for updated reviewer decisions.

A failed jump keeps the active building and its labels intact. A failed refresh
does not prevent editing or saving. The current building is highlighted and its
jump button disabled. Finish or cancel an unfinished polygon/cut before switching
buildings or submitting, so a navigation action cannot silently discard a sketch.
