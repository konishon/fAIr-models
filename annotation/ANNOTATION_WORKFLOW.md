# Local annotation and review workflow

The crop/prompt adapter is implemented in `edgetam_adapter.py`. It uses the
[pinned EdgeTAM image API](https://github.com/facebookresearch/EdgeTAM/blob/7711e012a30a2402c4eaab637bdb00a521302c91/sam2/sam2_image_predictor.py).
EdgeTAM suggests geometry. An annotator chooses every material class and edits
the polygons in QGIS; a reviewer approves the resulting labels separately.

There are no approved Tokha material labels or measured pilot speed results yet.
Existing pilot previews are review candidates, not a completed annotation pilot.

## Environments

Run the adapter in a separate annotation environment with NumPy, Rasterio,
Shapely 2 and pyproj. For assistance, install the pinned EdgeTAM checkout,
compatible PyTorch/torchvision and timm, and supply the actual EdgeTAM checkpoint.
Keep its stock `configs/edgetam.yaml` and 1024-pixel internal model resolution.
The service also works without a checkpoint for manual polygon handoff.

Verified setup (Python 3.14, system GDAL 3.12, CUDA GPU), from the project root:

```bash
git clone https://github.com/facebookresearch/EdgeTAM.git edgetam-src
git -C edgetam-src checkout 7711e012a30a2402c4eaab637bdb00a521302c91  # ships checkpoints/edgetam.pt
uv venv --system-site-packages --python /usr/bin/python3 .gdal-env   # GDAL: review/export + tests
uv pip install --python .gdal-env/bin/python rasterio "shapely>=2" pyyaml pytest
uv venv --system-site-packages --python /usr/bin/python3 .annot-env # EdgeTAM service
uv pip install --python .annot-env/bin/python rasterio "shapely>=2" pyyaml pytest \
  torch torchvision "timm==1.0.15" "huggingface_hub<1"  # timm 1.0.15 breaks on huggingface_hub 2.x
SAM2_BUILD_CUDA=0 uv pip install --python .annot-env/bin/python --no-build-isolation -e edgetam-src
```

Tests: `cd annotation && ../.gdal-env/bin/python -m pytest -q`. The service and QGIS
(`pyqgis`) handoff were smoke-tested on throwaway crops only; no labels were approved.

Run `review_workspace.py` and `export_labels.py` in the existing GDAL `osgeo`
environment. Neither EdgeTAM nor model training dependencies are needed for
GeoPackage review. Commands below are relative to the preparation workspace root;
`python` denotes the annotation environment and `python3` the GDAL environment.

## Review and assign crops before assistance

Inspect original-resolution imagery, footprints and coverage in QGIS. In a new
review CSV based on `pilot_v001/review.csv`, record the actual reviewer ID and set
`alignment_decision` and `coverage_decision` to `pass` only after review. Add an
`annotator_id` column assigning each eligible task to one person. Keep unresolved
or unusable tasks pending; correct geometry/coverage before passing them.

Lock each annotator's reviewed subset against the current spatial allocation:

```bash
python annotation/edgetam_adapter.py lock \
  --imagery /path/to/working-rgb.tif \
  --crops /path/to/pilot_v001/crop_manifest.json \
  --reviews /path/to/reviewed-assigned-tasks.csv \
  --spatial-package /path/to/density_splits_v001 \
  --annotator alice --output /path/to/new-alice-session.json
```

Only passed tasks assigned to that annotator are included. The adapter verifies
source versions, native pixel windows and transforms, and containment inside the
building's current training region. It rejects validation/test tasks. Locks are
versioned; source or assignment changes require a new manifest/output directory.
The lead coordinates assignment CSVs; this is a local workflow, not a shared web
task scheduler. Do not create conflicting assignments in separate CSV copies.

## Start the local handoff service

```bash
python annotation/edgetam_adapter.py serve \
  --manifest /path/to/new-alice-session.json \
  --annotator alice --output /path/to/annotation-sessions \
  --checkpoint /path/to/edgetam.pt
```

Omit `--checkpoint` for manual mode. The service listens only on
`127.0.0.1:8765`. Requests are serialized so prompts cannot accidentally use a
different crop's embedding. One active embedding is reused across prompts;
manual work does not compute an unused embedding. Persisted prompts, candidate
polygons and low-resolution refinement logits allow work to resume after restart.
Crop/model mismatches are rejected when reusing a candidate.

The JSON endpoints are:

| Endpoint | Required input | Result |
|---|---|---|
| `POST /crop` | `crop_id` | Native GeoTIFF path, crop CRS/transform and building ID |
| `POST /suggest` | `crop_id`; `points`, `box_bounds` or `previous_candidate` | GeoJSON suggestion path and candidate IDs |
| `POST /save` | `crop_id`, edited WGS84 `geometry`, human-chosen `material`; optional `candidate_id` | New unapproved zone GeoJSON |

Points are `[x,y,1]` for positive or `[x,y,0]` for negative, in the returned crop
CRS. Boxes are `[west,south,east,north]` in that CRS. Prompts must lie inside the
crop; positive points cannot be placed on invalid imagery. Use separate prompts
for mixed-roof material zones. A geometry score is not a material confidence.

## Edit in QGIS and save an explicit material

From the QGIS Python console, the standard-library helper below calls the service:

```python
import json
from urllib.request import Request, urlopen

def annotation_call(operation, **payload):
    request = Request(
        "http://127.0.0.1:8765/" + operation,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request) as response:
        return json.load(response)

# Select a real crop_id from the assigned session manifest.
crop = annotation_call("crop", crop_id=crop_id)
iface.addRasterLayer(crop["crop_path"], "Native annotation crop")
```

Set the QGIS project CRS to `crop["crs"]` when reading prompt coordinates. Call
`suggest` with points or a box, then open its returned GeoJSON with QGIS's vector
loader. Edit, split or redraw polygons so they follow actual material boundaries;
preserve holes. For an accurate footprint, manual editing can be used directly.
Keep the edited polygon layer in EPSG:4326 when sending geometry to `/save`.

```python
result = annotation_call("suggest", crop_id=crop_id, points=points_in_crop_crs)
iface.addVectorLayer(result["suggestions_path"], "Geometry suggestions", "ogr")

# After selecting and editing one WGS84 polygon in that layer:
feature = iface.activeLayer().selectedFeatures()[0]
saved = annotation_call(
    "save", crop_id=crop_id, geometry=json.loads(feature.geometry().asJson()),
    material=chosen_material, candidate_id=feature["candidate_id"],
)
```

`chosen_material` must be one of `cgi`, `concrete`, `tile`, `thatch`,
`other`, or explicit reviewed `background`. Uncertain areas are recorded in
the GeoPackage's `uncertain_areas` layer, not forced into a material class.
Every saved zone has a stable ID, source/building revision, crop reference,
annotator, timestamps and revision. Saved zones are `annotator_complete` with
no reviewer. Assistance is recorded even when the annotator redraws a suggestion.

## Import, review and merge through the annotation lead

Create one review-enabled GeoPackage per annotator from the current master:

```bash
python3 annotation/review_workspace.py create \
  /path/to/roof_annotations.gpkg /path/to/annotators/alice.gpkg
python3 annotation/review_workspace.py import \
  /path/to/annotators/alice.gpkg /path/to/zone-ID.geojson
```

The native SQLite backup preserves a consistent source snapshot. Existing outputs
and duplicate zone imports are rejected. Load the working copy in QGIS for
corrections. Editing geometry or class/material ID automatically increments its
revision, changes status to `needs_review`, clears approval and invalidates old
annotation/review timings. Such edits cannot retain eligibility for export.

After visual/material review, approve the current revision explicitly:

```bash
python3 annotation/review_workspace.py review /path/to/annotators/alice.gpkg ZONE_ID \
  --revision CURRENT_REVISION --reviewer reviewer_id \
  --decision approved --review-seconds MEASURED_SECONDS
```

Use `needs_review` or `rejected` to return a zone with `--notes`. Stale revision
requests fail. Approval runs the existing provenance, class/ID, geometry,
uncertainty and overlap checks in a transaction. Failed approval is rolled back.
Re-record annotation timing after further edits if the zone is used in a timing
study; missing timings do not prevent valid labels being reviewed/exported.

Merge approved work into a new master version:

```bash
python3 annotation/review_workspace.py merge \
  --base /path/to/roof_annotations.gpkg \
  --sources /path/to/annotators/alice.gpkg /path/to/annotators/bob.gpkg \
  --output /path/to/roof_annotations-v002.gpkg
python3 annotation/export_labels.py /path/to/roof_annotations-v002.gpkg \
  /path/to/datasets/v002/labels.geojson
```

The merge retains uncertainty geometry, accepts identical duplicates and rejects
conflicting zone revisions. It validates combined approved polygons before
committing. Reconcile conflicts explicitly; no annotator's work silently wins.

## Measure the actual pilot

Plan a controlled approximately 100-building comparison. Keep manual and assisted
study arms in separate working copies and decide method order/blinding before
measuring. The adapter records elapsed wall-clock time from loading a crop or the
previous save, including idle time; review seconds come from the reviewer's
stopwatch. These are not automatically measured active-work seconds.

```bash
python3 annotation/review_workspace.py summary \
  /path/to/study/manual.gpkg /path/to/study/assisted.gpkg
```

The summary counts approved unique buildings and per-material support, identifies
materials below the 50-building collection trigger, and computes descriptive
paired-building timing differences including review. Missing/unapproved timings
do not count. The 25% target is not assessable until 100 paired timed buildings
exist. Software cannot establish comparable difficulty, remove order effects or
prove a causal speed improvement. Do not merge both study alternatives for the
same roof into training; the lead selects one reviewed production version.

Final-test references remain manually drawn outside this assistance service.
No model score or automated tool approves an annotation. Real EdgeTAM checkpoint,
QGIS operator acceptance and the human-reviewed pilot remain required acceptance
checks; synthetic adapter tests do not satisfy those milestones.

## Web app (annotate, review, export)

`./run_pilot.sh web` (after `lock`) serves a local page at <http://127.0.0.1:8766> over the
same session and GeoPackage workflow: click include/exclude points per roof zone, pick an
EdgeTAM candidate or draw a polygon, choose the material, and save. Saved zones are clipped
to the building footprint and cut around existing zones, imported into the annotator
GeoPackage, and shown with their status. The Review tab approves, returns or rejects the
selected zone under the reviewer ID you type, recording the time since you selected it. The Export tab writes
`labels-*.geojson` from approved zones only, then builds training chips with
`models.dinov3s_roof_type.prepare_chips`. No material or approval is ever pre-filled. Polygon
vertex editing is not in the app; use QGIS (an edit resets approval). Chip building needs
approved labels in both training and validation regions; the assistance service only accepts
training crops, so validation labels must be drawn and approved separately.

## Roof types in the auto labeller (existing footprints)

A tuned copy of the HOT/MapSwipe auto labeller (`mapswipe-locate-tutorials/docs/builder/boxes.html`)
opens on the orthophoto tiles with the existing building outlines already loaded, `roof:material`
with the five roof classes preset, and Output set to Outlines.

- **Tiles:** `annotation/tile_server.py` serves the VRT with external overviews in `data/tokha/tiles/`
  (the source GeoTIFF is never modified). The page only accepts `https://` tile URLs, so it is exposed
  on the tailnet with `tailscale serve`.
- **Whole building, one material:** choose **Value**, pick a roof type (keys `1`-`5`) and tap the outline.
  Tapping with **Value** sets the outline under the tap (the last one drawn, if outlines overlap).
- **Part of a roof:** choose **Model**, pick the roof type, and tap that part of the roof. The model outlines just
  what you tapped as a new label; it never gives the whole footprint a type. Use **Draw** for parts the model
  gets wrong.
- **Mixed roofs:** either give the whole outline its main material with **Value** and then mark the exceptions
  with **Model**, or use **Cut**: drag a line across the outline from one side to the other, then tap each
  piece with **Value**. **Undo** joins cut pieces back.
- **Base plus exceptions:** on import, a whole outline you only gave a roof type is the base of its building, and
  model, drawn or cut parts are exceptions on top, so the base keeps only what the exceptions leave. Parts are
  clipped to the footprint (`--no-clip` keeps overspill).
- **Other areas:** `./run_pilot.sh labeller-area AREA.geojson` rewrites the default area and outlines
  (building_id only, never the owner or household attributes). Keep the area under about 5,000 tiles at zoom 20.
- **Into the pipeline:** download **Labels (GeoJSON)**, then `./run_pilot.sh labeller labels.geojson`.
  Pieces are matched to the footprints to restore `building_id`, rejoined across tile edges per building and
  material, and imported as `annotator_complete` zones. Unset buildings are left out, final-test
  buildings are refused, overlapping roof types stop the import with the building named, and a
  building that already has zones is skipped on a re-run. Nothing is approved unless you also set
  `APPROVE_AS=<your reviewer ID>`, which approves every imported zone as that named reviewer.
- The labeller applies a model only when you tap with **Model**; zones from **Cut** or **Draw** are
  recorded as `manual`, and untouched outlines you only gave a value as `footprint_manual`.

## Pre-labelling with a larger zero-shot model (SAM 2.1 Large)

`./run_pilot.sh prelabel AREA.geojson` (`FORCE=1` to replace the default file) prompts SAM 2.1 Large with a grid of
points inside every footprint and writes `docs/builder/default-prelabels.geojson`: candidate roof parts with **no roof
type**. The labeller loads them on top of the footprint outlines. Overlaps are resolved with the smallest part on top,
so a big roof mask becomes the "rest" under small parts. Weights: `checkpoints/sam2.1_hiera_large.pt` (loaded with
`weights_only=True`).

- It saves cutting and outlining, not the decision: you still give each part its roof type (**Value**), fix or delete
  bad parts (**Draw**, **Cut**, Review's Edit labels), and review. A part you give a type is imported as
  `sam2_prelabel`. Parts left without a type are ignored on import, and no pre-label is ever approved automatically.
- Trial on 10 mixed buildings (judged by eye, not scored): pitched roofs, single or mixed, come out well; on flat roofs
  it tends to pick out clutter (tanks, pots) and leave the main deck unmarked. That unmarked remainder is the
  building's base, which you set with **Value** on the footprint outline. Footprints that are visibly shifted against
  the imagery (building 202104) will give shifted parts.
- Keep the validation and final test labels manual, so the model is never scored on labels it helped draw.
- Next step once about 50 buildings per type are approved: use those labels to suggest the roof type of each part
  (few-shot, for example DINOv3 features of each part), then retrain the project's own model and use it as the
  pre-labeller.

### Pre-labelling the whole imagery in chunks

`./run_pilot.sh prelabel-grid` pre-labels every footprint in about 490 m chunks (the labeller allows 5,000 tiles at
zoom 20; a chunk is about 240) and writes `data/tokha/prelabels/<chunk>/` with `area.geojson`, `buildings.geojson`
(building_id only) and `prelabels-sam21.geojson`. Each building belongs to the chunk holding its centroid, so none is
pre-labelled twice. The job is resumable: a chunk is finished only when its prelabels file exists, and files are
written atomically. About 5.5 buildings per second, roughly 80 minutes for Tokha's 26,321 buildings.

- **Open a chunk:** `./run_pilot.sh chunk x03-y05` (or `centre-sample`), then hard-reload the labeller. The page names
  its area file after the chunk, so each chunk keeps its own saved labels in the browser and its own download name.
- **Import:** the download from any chunk goes through `./run_pilot.sh labeller` as before; buildings that already
  have zones are skipped, so chunks can be imported in any order.

## From labels to training data

1. **Label** in the labeller (chunks via `./run_pilot.sh chunk NAME`), then download **Labels (GeoJSON)**.
2. **Import:** `./run_pilot.sh labeller labels.geojson` (add `APPROVE_AS=<your reviewer ID>` to approve as that named human).
3. **Export and chips:** `export_labels.py` writes the approved labels, then
   `python -m models.dinov3s_roof_type.prepare_chips --spatial-package ... --labels ... --output ...` (from the model repo,
   in the annotation environment) builds the 256 px chips and the spatial train/validation split.

What the chain enforces, and what it means for the labelling plan:

- **Coverage:** reviewed roof pixels must cover urban, semi-urban and rural in **both** train and validation. The data has
  only 234 rural and 2,241 semi-urban training buildings, and 44 rural, 139 semi-urban and 2,189 urban validation buildings
  (7,402 urban train), so the rural and semi-urban validation buildings are the ones to label first.
- **Splits:** the split follows geography, so most chunks belong to one split. Final-test buildings are refused on import.
- **Validation is manual:** model-assisted zones (EdgeTAM, SAM pre-labels) on validation buildings are refused on import, and
  `chunk` loads pre-label parts for training buildings only. Label validation buildings with **Value**, **Draw** or **Cut**.
- **Overlaps:** footprints of neighbours often overlap (about 3% of buildings; a few are nested or duplicated). On import the
  smaller building keeps the overlap, zones already in the workspace win, every zone is inset by 2 mm so none touch, and
  overlaps of 1 m2 or more are listed by building ID so the footprint data can be checked.
- Labels are matched to footprints by overlap relative to the union, so a label for a building inside a bigger one goes to the
  building of its own size.

Verified on throwaway data: 240 synthetic labels across all six split and density groups went through import, approval,
export and `prepare_chips`, giving 473 training and 412 validation chips. Real training data still needs real, reviewed labels.

## Roof-type suggestions

`./run_pilot.sh suggest` (`SUGGEST_ARGS="--chunks x00-y00 --apply"` to choose chunks or apply) learns from your **approved**
zones and suggests a roof type for each pre-labelled part. Each building is encoded once with DINOv2 (timm, open weights);
a part's feature is the average of the patch features under it; a nearest-neighbour vote over your approved zones gives the
suggestion and a confidence. Output: `data/tokha/suggestions/<chunk>/prelabels-suggested.geojson`.

- **It needs your labels first.** A roof type is suggested only once it has at least 20 approved buildings
  (`--min-per-class`), and nothing runs with fewer than two such types. With no approved labels it stops and says so.
- **It reports how good it is,** leave-one-building-out: each approved zone is predicted without its own building, and the
  accuracy is printed next to the chance baseline, with the share and accuracy of confident suggestions. Check this before
  trusting any suggestion. On deliberately meaningless labels it scores 19% against 20% chance and is confident about none.
- **Suggestions are not labels.** By default they go in `suggested_roof_material`, which the labeller ignores. `--apply` also
  sets `roof:material` on parts at or above `--threshold` (0.8) so the labeller colours them. Every applied suggestion must be
  checked by a person; importing with `APPROVE_AS` approves whatever is in the download, so check the tiles first.
- **Training buildings only:** nothing is suggested for validation or test buildings, which stay manual.

## Training data in one step

`./run_pilot.sh training-data` exports the approved labels and builds the chips into a new timestamped folder under
`data/tokha/execution/training/`. It refuses, and creates nothing, when no label is approved.

## Where to start labelling

`./run_pilot.sh plan` (`PER_GROUP=60 ./run_pilot.sh plan` for more) picks the fewest chunks that put at least 30 buildings in
each of the six split x density groups, and prints the `chunk` command for each. For 30 per group that is 5 chunks and 180
buildings. Throwaway labels for exactly those buildings went through import, approval, export and the chip builder and gave
275 training and 232 validation chips, so the plan satisfies the chip builder's coverage rule. That is a first, small training
set; more buildings per group (and 20 or more per roof type, for suggestions) give a better model.

`./run_pilot.sh label x02-y02` opens a planned chunk with **only the buildings the plan needs from it**, and only the tiles
that contain them (about 40 instead of 240), so labelling everything you see is the whole job. The SAM parts load for the
training buildings only; the validation buildings in the same chunk have none and must be drawn by hand. Each planned chunk
is its own saved set in the browser (`x02-y02-plan`), and its download imports with `./run_pilot.sh labeller`. Some tiles at the
edge of an area may be empty; press **Next**.

## Roof types

`background` (0, only where explicitly reviewed), `cgi` (1), `concrete` (2), `tile` (3), `thatch` (4), `other` (5).

- **cgi** is corrugated metal and also asbestos or fibre-cement sheet, which cannot be told apart from metal in UAV imagery.
- **concrete** is a flat cast slab or terrace, including terraces with patterned floor tiles.
- **tile** is clay or slate roof tiles, including traditional jhingati.
- **thatch** is thatch or straw.
- **other** is a recognisable material outside the above (tarpaulin or plastic sheeting, wood, mud, stone slate). It is never for
  "not sure": unresolved areas go in the uncertain layer and are ignored.

The choice follows the national census categories (thatch or straw, galvanized iron, tile or slate, RCC, wood, mud, other),
keeping the ones that can be told apart from the air. The class names are defined in `annotation/export_labels.py`, the model's
`data.py` and `stac-item.json`, the labeller's default values in `boxes.html`, and the guidelines. The six IDs are unchanged, so
the model's output size is the same. The `resolved_config.yaml` snapshots inside the generated spatial package still show the
old names on purpose; that package is immutable and does not read them.

## Zero-shot auto-labelling (experimental, not recommended yet)

`./run_pilot.sh autolabel` names each SAM part of a training building with one of the roof types, zero-shot: the part is cut
out with everything outside it blanked and compared (LAION CLIP ViT-L/14, via open_clip) with plain-language descriptions of
each roof type plus "not a roof" descriptions (solar panels, water tank, vegetation, shadow, ground, vehicle, laundry), so
clutter is left unset. Output: `data/tokha/autolabels/<chunk>/prelabels-auto.geojson` with `roof:material` set where the
confidence is at least 0.5 (`AUTOLABEL_ARGS="--chunks x02-y02 --threshold 0.6"` to choose). A chunk takes seconds.
`./run_pilot.sh audit-sample` draws a sample on contact sheets with an `audit.csv`; fill the `correct` column with y or n (or
the true type in `true_class`) and `./run_pilot.sh audit-score audit.csv` reports accuracy overall, per type and by confidence.

**Observed quality is poor.** On a first look at 40 sampled parts of chunk `x02-y02` (my eyeballing, not ground truth, so
audit it yourself), only a handful of the guesses looked right. Red corrugated sheet was often called `other` or `tile`, small
red patches on concrete terraces were called `cgi` or `thatch`, a pitched tile roof was called `concrete`, and confidence did
not separate right from wrong (wrong guesses scored 0.8 to 0.97). On the whole chunk it called 30 parts concrete against 156
tile and 223 other, in an area that is mostly flat concrete. Reasons: a general image-text model has not seen 4 cm roof
imagery or your class definitions, and many SAM parts are small objects on a roof, not the roof surface. Do not import these
as labels. They are kept as a baseline to beat.

What works better, and needs only a short manual start: label a seed of buildings in the labeller, then
`./run_pilot.sh suggest` (DINOv2 features and a vote over your approved zones, with a leave-one-building-out accuracy check).

## Using the suggester, step by step

The suggester learns from your approved labels, so it starts after a short manual seed. Training buildings only: approved zones
on validation or test buildings are ignored, so validation labels never teach it.

1. **Seed:** label the first planned chunks by hand (`./run_pilot.sh label x02-y02`, then `x03-y14`), download, and import with
   `APPROVE_AS=<your reviewer ID> ./run_pilot.sh labeller <file>`. A roof type is suggested only once it has enough approved
   training buildings: 20 by default, or lower it with `--min-per-class 10` to start earlier (more shaky). Rare types simply
   are not suggested and stay manual.
2. **Suggest:** `SUGGEST_ARGS="--chunks x03-y08 --apply --min-per-class 10" ./run_pilot.sh suggest`. Read the printed
   leave-one-building-out accuracy and the chance baseline first; if the accuracy is not clearly above chance, do not use it.
3. **Review, do not trust:** `SUGGESTIONS=1 ./run_pilot.sh label x03-y08` opens that chunk with the suggested types applied, so
   each part is coloured. Look at every one and fix the wrong ones with **Value**. Anything you leave unchanged is imported as
   your label, and `APPROVE_AS` approves whatever is in the download, so only download after checking.
4. **Import and repeat:** import and approve, then run `suggest` again; with more approved examples it gets better.

Tested on throwaway data: with meaningless labels the check reports about chance (21.7% against 20%), 120 validation zones
were ignored, and the chunk opened with suggestions on training buildings only.

## Approving labels

Approving records you, by name, as the reviewer of a zone; only approved zones become training data. Three ways:

- **At import:** `APPROVE_AS=<your reviewer ID> ./run_pilot.sh labeller <file>` imports and approves everything in the file.
- **After import, in bulk:** `REVIEWER=<your reviewer ID> ./run_pilot.sh approve` lists the zones still waiting (by roof type and by
  origin, calling out any made by a model) and approves them all once you type `yes`. Use it when you import first, look at the
  result in QGIS or the labeller, and approve after.
- **One at a time:** `REVIEWER=<id> ./run_pilot.sh review ZONE_ID REVISION SECONDS` (a freshly imported zone is revision 1).

Review time is recorded as 0 for the bulk routes, not measured. The annotation web app's Review tab only shows zones drawn in its
own crop session, not zones imported from the labeller.

### Approving in a web page

`./run_pilot.sh approve-app` serves a page (the **Import labels…** button takes the file you downloaded from the labeller, so nothing has to be copied to this machine; it uses the same rules as `./run_pilot.sh labeller` and says what it left out) (port 8773, `APPROVE_PORT` to change) listing the zones imported from the labeller, one
card per building with its zones drawn on the imagery. Per building (or per zone) you can approve, reject or send it back, and
correct a roof type from the dropdown (a corrected zone returns to "needs review" with a new revision, then you approve it).
Filters cover status, roof type and origin (model-made or by hand); model-made zones are flagged. "Approve this page" and "Approve
all matching…" ask you to confirm the count first and run in batches. Enter your reviewer ID once at the top; approvals are
recorded under it, so approve only zones you have looked at. It is on the tailnet at <https://naxa-c1.tail34200c.ts.net:8445/>
via `tailscale serve --bg --https=8445 8773` (remove with `tailscale serve --https=8445 off`).

### Labels reach the review app by themselves

The labeller sends its labels to the review app about 3 seconds after each change, so there is no download or import step. The
panel under "Saved in this browser" says what happened ("Review app at 05:17: 4 sent, 0 already up to date"). It sends the same
file that **Download** would, and the review app treats each send as an update:

- a building not seen before is added as a waiting zone;
- a building whose label changed while still waiting is **replaced** (relabel it as often as you like);
- a building you have approved, rejected or corrected in the review app is **left alone**, and the panel says how many;
- a label you delete in the labeller is not removed from the review app: reject that zone there.

Only the labeller's own address may send labels (`--allow-origin`, set in `run_pilot.sh approve-app`); every other call must be
JSON from the review page itself, and other websites get 403, so a page open in another tab cannot approve anything. If the review
app is down the labeller says so, the labels stay safe in the browser, and Download plus **Import labels…** still work. To stop
sending, run `localStorage.setItem("labelSyncUrl","off")` in the browser console of the labeller; to send somewhere else, set
that key to the address. The annotation web app on port 8766 does not yet have these origin checks.

## Labelling and approving in the review app (the quickest route)

Open the review app (`./run_pilot.sh approve-app`, <https://naxa-c1.tail34200c.ts.net:8445/>), type your reviewer ID once, and press
**Label: one click per building**. It lists the buildings the labelling plan needs (180 for 30 per group; `PER_GROUP` to change),
each a card with the imagery, the building outline and five roof-type buttons. One click, or keys 1 to 5 for the highlighted card
(`S` skips it), gives the whole building that type and approves it under your ID. Click another button to change your mind. The
progress line shows done per group, and "Group" picks one group.

- Training buildings can show a weak model guess (`./run_pilot.sh propose` makes them; CLIP zero-shot, often wrong, see the
  zero-shot section). It is a hint, not a label; untick the box to hide it. Validation buildings never show a guess, because
  validation labels must be your own judgement.
- This is whole-building labelling: a building with several materials needs the labeller's **Cut** or **Model** tools (those
  labels reach the Review tab by themselves). Skip such buildings here.
- When all six groups are done (or enough of each), run `./run_pilot.sh training-data`.
