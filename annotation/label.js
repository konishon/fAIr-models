import { entries, get, set, update } from "https://cdn.jsdelivr.net/npm/idb-keyval@6.3.0/+esm";
import { cutRing } from "./cut-tools.js";

const classes = ["cgi", "concrete", "tile", "thatch", "other"];
const colours = ["#3399ff", "#aaaaaa", "#ee4444", "#aa7733", "#22cc22"];
const config = window.ROOF_LABEL_CONFIG;
const panel = document.createElement("section");
panel.id = "guided-editor";
panel.innerHTML = `<div class="toolbar"><div class="heading"><h1>Roof material labeling</h1><a href="/review" target="_blank" rel="noopener">Human review</a><button data-action="retry">Reconnect</button></div>
<p class="instructions">Select a zone, then choose its material. Cut mixed roofs or draw a material zone. Unclassified areas remain drafts.</p><strong id="guided-title"></strong> <button data-action="previous">Previous</button>
<button data-action="next">Next</button>
<label>Uncertainty / skip reason <select id="guided-reason">
<option value="">No uncertainty</option><option value="unclear_imagery">Unclear imagery</option>
<option value="shadow">Shadow or obstruction</option><option value="footprint_misalignment">Footprint misalignment</option>
<option value="uncertain_material">Cannot identify material</option><option value="mixed_material">Mixed material needs inspection</option>
<option value="return_later">Return later</option></select></label><button data-action="skip">Keep draft &amp; skip</button>
<button data-action="undo">Undo</button><button data-action="export">Download GeoJSON</button>
<button data-action="backup">Back up all drafts</button><button data-action="restore">Restore drafts</button>
<input id="guided-backup-file" type="file" accept=".json,application/json" hidden>
<button data-action="save">Save &amp; next</button><span id="guided-save-state" role="status" aria-live="polite"></span><span id="guided-unfinished" role="status"></span><button data-action="unfinished">Select unfinished zone</button><div id="guided-materials"></div>
<label>Tool <select id="guided-tool"><option value="select">Select zone</option><option value="cut">Straight cut (drag)</option><option value="draw">Draw polygon (click vertices)</option></select></label>
<button data-action="finish">Finish polygon</button><button data-action="point-undo">Undo last point</button><button data-action="cancel">Cancel drawing</button><span id="guided-drawing-status" role="status"></span>
<div class="imagery-controls"><label><input id="guided-overlays" type="checkbox" checked> Show zones (O)</label>
<label>Zone fill <input id="guided-opacity" type="range" min="0" max="80" step="5" value="25"> <output id="guided-opacity-value">25%</output></label>
<button data-action="fit">Fit building (F)</button><span>Uniform roof: choose material 1–5, then Enter to save &amp; next.</span></div>
<details id="guided-guide"><summary>Material reference guide</summary>
<p>Compare with reviewer-approved manual training examples from this imagery. White lines show the building boundary; roof colors are unaltered. If unsure, keep an uncertain draft.</p>
<button data-action="examples">Load / refresh examples</button><span id="guided-examples-status" role="status" aria-live="polite"></span>
<div id="guided-examples"></div></details>
<details id="guided-tasks-panel"><summary>Building queue</summary>
<label>Show <select id="guided-queue-filter"><option value="all">All buildings</option><option value="open">Unfinished</option>
<option value="uncertain">Uncertain / skipped</option><option value="returned">Returned for correction</option>
<option value="waiting">Waiting for review</option><option value="protected">Protected / reviewed</option></select></label>
<button data-action="queue-refresh">Refresh queue</button><p id="guided-queue-count" role="status" aria-live="polite">Loading queue…</p>
<ul id="guided-tasks" aria-label="Assigned building queue"></ul></details>
<p id="guided-queue-status" role="status" aria-live="polite"></p>
<p id="guided-correction" role="status" aria-live="polite"></p>
<p id="guided-message" role="status" aria-live="polite">Connecting to your labeling queue…</p></div><div id="guided-map" aria-label="Building imagery and roof zones"></div>`;
document.body.append(panel);
const $ = id => panel.querySelector(`#guided-${id}`);
const button = action => panel.querySelector(`[data-action="${action}"]`);
let map, queue = [], index = 0, features = [], selected = 0, material = "cgi", protectedBuilding = false;
let undo = [], vertices = [], start = null, busy = false, valid = false, validation = 0, footprint, reason = "", submitted = false, correction = null;
const sessionSaved = new Set();
let examplesLoading = false;
let queueOverview = [], taskButtons = [];
const collection = fs => ({type:"FeatureCollection", features:fs});
const building = () => queue[index];
const endpoint = () => new URL(config.endpoint, window.location.href).href;
const progressKey = () => `guided:${endpoint()}:progress`;
const key = () => `guided:${endpoint()}:${building()}`;
const missing = () => features.flatMap((f, i) => classes.includes(f.properties["roof:material"]) ? [] : [i]);
const say = message => { $("message").textContent = message; };
async function api(operation, extra = {}) {
  const response = await fetch(endpoint(), {method:"POST", headers:{"Content-Type":"application/json"},
    body:JSON.stringify({operation, building_id:building(), features, correction_token:correction?.token, ...extra})});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}
button("examples").onclick = async () => {
  if (examplesLoading) return;
  examplesLoading = true; button("examples").disabled = true;
  $("examples-status").textContent = "Loading approved examples…";
  $("examples").replaceChildren();
  try {
    const response = await fetch(new URL("/api/material-examples", endpoint()));
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
    for (const cls of classes) {
      const section = document.createElement("section");
      const heading = document.createElement("h2"); heading.textContent = cls === "cgi" ? "Metal sheet (cgi)" : cls;
      section.append(heading);
      const examples = data[cls] || [];
      if (!examples.length) {
        const empty = document.createElement("p"); empty.textContent = "No suitable approved local example yet."; section.append(empty);
      }
      for (const example of examples) {
        const figure = document.createElement("figure"), image = document.createElement("img"), caption = document.createElement("figcaption");
        image.src = example.image; image.alt = `${cls} reference: building ${example.building_id}`; image.loading = "lazy";
        image.onerror = () => {image.hidden = true; caption.textContent = "Reference is unavailable or no longer approved. Refresh examples.";};
        caption.textContent = `Building ${example.building_id} · reviewed by ${example.reviewers.join(", ")}`;
        figure.append(image, caption); section.append(figure);
      }
      $("examples").append(section);
    }
    $("examples-status").textContent = "Only approved manual training labels are shown. Mixed roofs and holdout buildings are excluded.";
  } catch (error) {$("examples-status").textContent = `Examples unavailable: ${error.message}. You can keep labeling and retry.`;}
  finally {examplesLoading = false; button("examples").disabled = false;}
};
function renderQueuePanel() {
  const filter = $("queue-filter").value || "all";
  const labels = {open:"Unfinished", uncertain:"Uncertain / skipped", returned:"Returned for correction", waiting:"Waiting for review", protected:"Protected / reviewed"};
  const reasons = {unclear_imagery:"unclear imagery", shadow:"shadow or obstruction", footprint_misalignment:"footprint misalignment", uncertain_material:"uncertain material", mixed_material:"mixed material", return_later:"return later"};
  const shown = queueOverview.filter(item => filter === "all" || item.state === filter);
  $("tasks").replaceChildren(); taskButtons = [];
  for (const item of shown) {
    const li = document.createElement("li"), jump = document.createElement("button");
    jump.textContent = `Building ${item.building_id} · ${labels[item.state]}${item.reason ? ` · ${reasons[item.reason] || item.reason}` : ""}`;
    jump.disabled = busy || !!vertices.length || !!start || item.building_id === building(); jump.setAttribute("aria-current",String(item.building_id === building()));
    jump.onclick = () => run(async () => {
      await persist();
      const targetQueue = queueOverview.map(row=>row.building_id);
      await load(targetQueue.indexOf(item.building_id), targetQueue);
      await refreshQueuePanel();
    });
    li.append(jump); $("tasks").append(li); taskButtons.push({button:jump,building_id:item.building_id});
  }
  const counts = Object.entries(labels).map(([state,label])=>`${label}: ${queueOverview.filter(item=>item.state===state).length}`).join(" · ");
  $("queue-count").textContent = `${shown.length} shown / ${queueOverview.length} buildings · ${counts}${shown.length ? "" : " · No buildings match this filter."}`;
}
async function refreshQueuePanel(report) {
  try {
    const latest = report || await api("queue");
    const stored = new Map(await entries());
    queueOverview = latest.buildings.map(building_id => {
      const draft = stored.get(`guided:${endpoint()}:${building_id}`);
      let state = latest.states?.[building_id] || "open", note = "";
      if (latest.returned?.includes(building_id)) state = "returned";
      if (!["protected","returned"].includes(state)) {
        if (draft?.reason && !draft.submitted) {state="uncertain";note=draft.reason;}
        else if (draft) state = draft.submitted ? "waiting" : "open";
      }
      return {building_id,state,reason:note};
    });
    renderQueuePanel();
  } catch (error) {$("queue-count").textContent = `Queue unavailable: ${error.message}. Refresh to retry; your active draft is unchanged.`;}
}
button("queue-refresh").onclick = () => run(async () => {if(features.length)await persist();await refreshQueuePanel();});
$("queue-filter").onchange = renderQueuePanel;
function backupDraft(draft) {
  return {features:draft.features, reason:draft.reason || "", submitted:!!draft.submitted,
          correction_token:draft.correction_token || null, undo:[]};
}
function parseBackup(data) {
  if (!data || data.format !== "roof-label-drafts" || data.version !== 1 || !Array.isArray(data.drafts)
      || data.service !== endpoint() || data.imagery !== config.imagery) {
    throw new Error("Expected a roof draft backup from this labeling service and imagery");
  }
  const ids = new Set(), reasons = ["", "unclear_imagery", "shadow", "footprint_misalignment", "uncertain_material", "mixed_material", "return_later"];
  for (const item of data.drafts) {
    const draft = item?.draft;
    if (!Number.isSafeInteger(item?.building_id) || item.building_id < 0 || ids.has(item.building_id)
        || !draft || !Array.isArray(draft.features) || !draft.features.length || !reasons.includes(draft.reason)
        || typeof draft.submitted !== "boolean"
        || !(draft.correction_token === null || typeof draft.correction_token === "string")
        || draft.features.some(f => f?.type !== "Feature" || f.properties?.building_id !== item.building_id
          || !(f.properties["roof:material"] === null || classes.includes(f.properties["roof:material"]))
          || !["Polygon", "MultiPolygon"].includes(f.geometry?.type))) {
      throw new Error("Invalid or duplicate building draft in backup");
    }
    ids.add(item.building_id);
  }
  return data.drafts;
}
button("backup").onclick = () => run(async () => {
  const prefix = `guided:${endpoint()}:`, drafts = new Map();
  for (const [storedKey, draft] of await entries()) {
    if (typeof storedKey === "string" && storedKey.startsWith(prefix) && /^\d+$/.test(storedKey.slice(prefix.length))) {
      drafts.set(Number(storedKey.slice(prefix.length)), backupDraft(draft));
    }
  }
  if (features.length) drafts.set(building(), backupDraft({features,reason,submitted,correction_token:correction?.token}));
  const data = {format:"roof-label-drafts", version:1, service:endpoint(), imagery:config.imagery,
    drafts:[...drafts].map(([building_id,draft])=>({building_id,draft}))};
  const url = URL.createObjectURL(new Blob([JSON.stringify(data)], {type:"application/json"}));
  const link = document.createElement("a"); link.href=url; link.download="roof-label-drafts.json"; link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
  say(`Downloaded ${drafts.size} building drafts. Undo history is excluded; approvals are unchanged.`);
});
button("restore").onclick = () => $("backup-file").click();
$("backup-file").onchange = () => run(async () => {
  const file = $("backup-file").files[0]; $("backup-file").value = "";
  if (!file) return;
  const drafts = parseBackup(JSON.parse(await file.text()));
  const planned = new Set((await api("queue")).buildings), incoming = [];
  let kept = 0, protectedCount = 0;
  // Validate the entire incoming set before writing any restored draft.
  for (const item of drafts) {
    if (!planned.has(item.building_id)) throw new Error(`Building ${item.building_id} is outside the current plan`);
    const storedKey = `guided:${endpoint()}:${item.building_id}`;
    if (await get(storedKey) || (item.building_id === building() && (undo.length || reason || submitted))) {kept++;continue;}
    const current = await api("load", {building_id:item.building_id});
    if (current.protected || (current.correction?.token || null) !== item.draft.correction_token) {protectedCount++;continue;}
    await api("validate_draft", {building_id:item.building_id, features:item.draft.features});
    incoming.push([storedKey, {...backupDraft(item.draft),submitted:false}, current]);
  }
  let restored = 0, active = null;
  try {
    for (const [storedKey,draft,current] of incoming) {
      // update checks existing data inside its write transaction, including other tabs' saves.
      let inserted = false;
      await update(storedKey, existing => {if(existing !== undefined){kept++;return existing;}inserted=true;return draft;});
      if (inserted) {restored++;if(storedKey === key())active={draft,current};}
    }
  } catch (error) {
    throw new Error(`${restored} drafts restored before storage failed. Existing drafts were kept; retry to restore the rest. ${error.message}`);
  } finally {
    // Keep the active view consistent even if a later import write fails.
    if (active) {
      features=active.draft.features; undo=[]; reason=active.draft.reason; submitted=false;
      correction=active.current.correction || null; $("reason").value=reason;
      valid=false; ++validation; render(); await validate();
    }
  }
  // Reload without persisting the untouched initial footprint over an imported draft.
  await load();
  say(`Restored ${restored} drafts; kept ${kept} existing drafts; skipped ${protectedCount} protected or superseded drafts. Nothing was submitted.`);
});
function controls() {
  const unavailable = busy || !features.length || !map?.getSource("zones");
  const drawing = !!vertices.length || !!start;
  for (const el of panel.querySelectorAll("button, select")) el.disabled = unavailable;
  button("retry").disabled = busy || drawing;
  button("queue-refresh").disabled = busy;
  $("queue-filter").disabled = busy || !queueOverview.length;
  for (const task of taskButtons) {
    task.button.disabled = busy || drawing || task.building_id === building();
    task.button.setAttribute("aria-current",String(task.building_id === building()));
  }
  button("backup").disabled = busy;
  button("restore").disabled = busy || drawing;
  button("examples").disabled = examplesLoading;
  for (const action of ["save", "undo", "finish"]) button(action).disabled = unavailable || protectedBuilding ||
    (action === "save" ? !valid || !!reason || drawing : action === "undo" ? !undo.length : vertices.length < 3);
  for (const el of $("materials").children) {
    el.disabled = unavailable || protectedBuilding || !$("overlays").checked;
    el.setAttribute("aria-pressed", String(el.dataset.material === material));
    el.style.outline = el.dataset.material === material ? "3px solid #111" : "";
  }
  $("tool").disabled = unavailable || protectedBuilding || !$("overlays").checked;
  $("overlays").disabled = unavailable;
  $("opacity").disabled = unavailable || !$("overlays").checked;
  $("reason").disabled = unavailable || protectedBuilding;
  button("skip").disabled = unavailable || protectedBuilding || drawing;
  button("point-undo").disabled = unavailable || protectedBuilding || !vertices.length;
  $("drawing-status").textContent = vertices.length ? `${vertices.length} polygon vertices · ${vertices.length < 3 ? "add at least 3 to finish" : "ready to finish"}` : start ? "Release to cut; Escape cancels" : $("tool").value === "cut" ? "Drag through the selected zone; use Select zone to pan or pinch-zoom." : "";
  button("unfinished").disabled = unavailable || !$("overlays").checked || !missing().length;
  $("unfinished").textContent = features.length ? `${missing().length} of ${features.length} zones unclassified` : "";
  button("previous").disabled = unavailable || drawing || index === 0;
  button("next").disabled = unavailable || drawing || index === queue.length-1;
  button("save").textContent = index < queue.length-1 ? "Save & next (Enter)" : "Save for review (Enter)";
  $("title").textContent = queue.length ? `Building ${building()} · ${index+1} / ${queue.length} · ${sessionSaved.size} submitted this session${protectedBuilding ? " · reviewed, read-only" : ""}` : "Loading buildings…";
}
function render() {
  map.getSource("zones").setData(collection(features.map((f,i) => ({...f, properties:{...f.properties,
    zone_index:i, selected:i===selected, correction_zone:!!correction && !!f.properties.correction_zone, unfinished:!classes.includes(f.properties["roof:material"]), colour:colours[classes.indexOf(f.properties["roof:material"])] || "#ff8c00"}}))));
  const line = start ? [start.from, start.to] : vertices;
  const sketch = vertices.map(point=>({type:"Feature",properties:{},geometry:{type:"Point",coordinates:point}}));
  if (line.length > 1) sketch.unshift({type:"Feature",properties:{},geometry:{type:"LineString",coordinates:line}});
  map.getSource("sketch").setData(collection(sketch));
  controls();
}
async function persist() {
  $("save-state").textContent = "Saving draft…";
  try {
    await set(key(), {features, undo, reason, submitted, correction_token:correction?.token});
    await set(progressKey(), {building_id:building()});
  } catch (error) {
    $("save-state").textContent = "Browser save failed — download GeoJSON to keep your edits.";
    throw error;
  }
  $("save-state").textContent = submitted ? "Waiting for human review" : reason ? "Uncertain draft saved in this browser" : "Draft saved in this browser";
  if (queueOverview.length) {
    queueOverview = queueOverview.map(item=>item.building_id === building() ? {...item,
      state:protectedBuilding ? "protected" : correction ? "returned" : submitted ? "waiting" : reason ? "uncertain" : "open",
      reason:!protectedBuilding && !correction && !submitted ? reason : ""} : item);
    renderQueuePanel();
  }
}
function fitBuilding() {
  if (!footprint) return;
  const bounds = new maplibregl.LngLatBounds();
  const walk = value => {if (typeof value[0] === "number") bounds.extend(value); else value.forEach(walk);};
  walk(footprint.coordinates); map.fitBounds(bounds, {padding:70, maxZoom:23, animate:false});
}
function showOverlays() {
  const visible = $("overlays").checked;
  for (const layer of ["zones-fill", "zones-line", "unfinished", "correction", "footprint", "sketch", "sketch-points"]) {
    map.setLayoutProperty(layer, "visibility", visible ? "visible" : "none");
  }
  if (!visible) {vertices = []; cancelCut(); render();}
  syncTool(); controls();
}
function cancelCut() {
  const previous = start; start = null;
  if (previous && map.getCanvas().hasPointerCapture(previous.id)) map.getCanvas().releasePointerCapture(previous.id);
  if (map?.getSource("sketch")) render();
}
function syncTool() {
  const cutting = $("tool").value === "cut" && $("overlays").checked && !protectedBuilding;
  map.dragPan[cutting ? "disable" : "enable"]();
  map.touchZoomRotate[cutting ? "disable" : "enable"]();
  map.getCanvas().style.touchAction = cutting ? "none" : "";
}
button("fit").onclick = fitBuilding;
$("overlays").onchange = showOverlays;
$("opacity").oninput = () => {
  map.setPaintProperty("zones-fill", "fill-opacity", Number($("opacity").value) / 100);
  $("opacity-value").textContent = `${$("opacity").value}%`;
};
async function validate() {
  const version = ++validation;
  valid = false; controls();
  if (protectedBuilding) {controls(); return;}
  if (reason) {say("Uncertain draft saved in this browser. Clear the reason once resolved before submitting."); return;}
  if (submitted) {say("Saved for human review."); return;}
  try {
    await api("validate");
    if (version !== validation) return;
    valid = true; say("All zones classified. Ready to save for human review.");
  } catch (error) { if (version === validation) say(`Draft: ${error.message}`); }
  controls();
}
async function change(next) {
  $("queue-status").textContent = "";
  $("save-state").textContent = "Unsaved edits";
  valid = false; submitted = false; ++validation;
  undo.push(structuredClone(features));
  features = next; selected = Math.min(selected, features.length-1); vertices = [];
  render(); await persist(); await validate();
}
async function run(task) {
  if (busy) return;
  busy = true; controls();
  try { await task(); } catch (error) { say(error.message + " Edits remain available; retry when ready."); }
  finally {busy = false; controls();}
}
async function load(targetIndex = index, targetQueue = queue) {
  if(vertices.length || start)throw new Error("Finish or cancel the current drawing before switching buildings");
  const target = targetQueue[targetIndex];
  if (target === undefined) throw new Error("Building is outside the queue");
  const data = await api("load", {building_id:target});
  const nextCorrection = data.correction || null;
  let saved = data.protected ? null : await get(`guided:${endpoint()}:${target}`);
  if (nextCorrection && saved?.correction_token !== nextCorrection.token) saved = null;
  await set(progressKey(), {building_id:target});
  // Commit navigation only after network and browser storage reads/writes succeed.
  cancelCut(); queue = targetQueue; index = targetIndex;
  ++validation; valid = false; vertices = [];
  footprint = data.footprint; protectedBuilding = data.protected; correction = nextCorrection;
  $("correction").textContent = correction ? `Reviewer ${correction.reviewer}: ${correction.reason} — magenta outlines mark zones to fix.` : "";
  features = saved?.features || (data.features.length ? data.features : [{type:"Feature", geometry:footprint,
    properties:{building_id:building(), "roof:material":null, source:"drawn by hand"}}]);
  undo = saved?.undo || []; selected = 0;
  reason = saved?.reason || ""; submitted = saved ? !!saved.submitted : !!data.submitted; $("reason").value = reason;
  map.getSource("footprint").setData(collection([{type:"Feature",properties:{},geometry:footprint}]));
  $("save-state").textContent = protectedBuilding ? "Reviewed — read-only" : correction ? "Returned for correction — resubmit after fixing" : submitted ? "Waiting for human review" : saved ? "Draft restored from this browser" : data.features.length ? "Loaded from workspace" : "New building — choose a material";
  fitBuilding(); syncTool();
  render(); await validate();
  if (protectedBuilding) say("Protected annotations are read-only. Use the review app for corrections.");
}
async function move(delta) {
  await persist();
  await load(index + delta);
  await refreshQueuePanel();
}
for (const [i, cls] of classes.entries()) {
  const el = document.createElement("button"); el.dataset.material = cls;
  el.textContent = `${i+1}: ${cls === "cgi" ? "Metal sheet (cgi)" : cls}`;
  el.style.borderBottom = `5px solid ${colours[i]}`;
  el.onclick = () => run(async () => {
    if (protectedBuilding) return;
    material = cls;
    if (selected >= 0 && $("tool").value !== "draw") {
      const next = structuredClone(features); next[selected].properties["roof:material"] = cls;
      await change(next);
    } else controls();
  });
  $("materials").append(el);
}
button("previous").onclick = () => run(() => move(-1));
button("next").onclick = () => run(() => move(1));
button("skip").onclick = () => run(async () => {
  if (protectedBuilding) return;
  if (!reason) {say("Choose a reason before skipping. Your draft is kept."); $("reason").focus(); return;}
  await persist();
  if (index < queue.length-1) await move(1);
  else say("Uncertain draft saved in this browser. End of queue.");
});
$("reason").onchange = () => run(async () => {
  if (protectedBuilding) return;
  reason = $("reason").value; submitted = false; $("queue-status").textContent = "";
  valid = false; ++validation; controls(); await persist(); await validate();
});
button("unfinished").onclick = () => {
  const indices = missing();
  selected = indices.find(i => i > selected) ?? indices[0] ?? selected;
  $("tool").value = "select"; vertices = []; cancelCut(); syncTool(); render();
};
button("undo").onclick = () => run(async () => {
  if (protectedBuilding || !undo.length) return;
  $("queue-status").textContent = "";
  valid = false; submitted = false; ++validation;
  features = undo.pop(); selected = 0; vertices = []; render(); await persist(); await validate();
});
button("point-undo").onclick = () => {vertices.pop(); render();};
button("cancel").onclick = () => {vertices = []; cancelCut(); render();};
button("finish").onclick = () => run(async () => {
  if (protectedBuilding || vertices.length < 3) return;
  const data = await api("draw", {geometry:{type:"Polygon", coordinates:[[...vertices,vertices[0]]]}, material});
  await change(data.features);
});
button("save").onclick = () => run(async () => {
  if (protectedBuilding || !valid || reason) return;
  await persist();
  $("save-state").textContent = "Submitting for human review…";
  try {await api("save");}
  catch (error) {$("save-state").textContent = "Submission failed — draft kept; retry Save."; throw error;}
  $("queue-status").textContent = "";
  sessionSaved.add(building()); submitted = true; valid = false;
  await persist(); say("Saved for human review.");
  await openQueue();
});
button("export").onclick = () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify({...collection(features), building_id:building(), annotation_status:reason ? "uncertain_draft" : submitted ? "waiting_for_review" : "draft", uncertainty_reason:reason || null})], {type:"application/geo+json"}));
  const link = document.createElement("a"); link.href=url; link.download=`building-${building()}.geojson`; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$("tool").onchange = () => {vertices=[]; cancelCut(); syncTool(); render();};
button("retry").onclick = () => run(openQueue);
async function openQueue() {
  if (features.length) await persist();
  const queueResponse = await api("queue");
  const nextQueue = queueResponse.buildings;
  if (!nextQueue.length) throw new Error("The labelling queue is empty");
  const progress = await get(progressKey());
  let nextIndex = Math.max(0, nextQueue.indexOf(progress?.building_id));
  let complete = true;
  const candidates = [...(queueResponse.returned || []), ...nextQueue.slice(nextIndex), ...nextQueue.slice(0, nextIndex)];
  for (const candidate of candidates) {
    const state = queueResponse.states?.[candidate];
    if (state === "protected") continue;
    const draft = await get(`guided:${endpoint()}:${candidate}`);
    if (state === "returned" || queueResponse.returned?.includes(candidate)
        || (!draft?.submitted && (state !== "waiting" || (draft && !draft.submitted)))) {
      nextIndex = nextQueue.indexOf(candidate); complete = false; break;
    }
  }
  if (!map) {
    map = new maplibregl.Map({container:$("map"), style:{version:8,sources:{imagery:{type:"raster",
      tiles:[config.imagery],tileSize:256,maxzoom:22}},
      layers:[{id:"imagery",type:"raster",source:"imagery"}]},center:[85.32,27.77],zoom:18,maxZoom:24});
    map.doubleClickZoom.disable();
    await new Promise(resolve => map.once("load",resolve));
    for (const name of ["zones","footprint","sketch"]) map.addSource(name,{type:"geojson",data:collection([])});
    map.addLayer({id:"zones-fill",type:"fill",source:"zones",paint:{"fill-color":["get","colour"],"fill-opacity":0.25}});
    map.addLayer({id:"zones-line",type:"line",source:"zones",paint:{"line-color":["case",["get","selected"],"#ffff00",["get","colour"]],"line-width":["case",["get","selected"],4,2]}});
    map.addLayer({id:"unfinished",type:"line",source:"zones",filter:["all",["==",["get","unfinished"],true],["==",["get","selected"],false]],paint:{"line-color":"#ff8c00","line-width":3,"line-dasharray":[2,2]}});
    map.addLayer({id:"correction",type:"line",source:"zones",filter:["==",["get","correction_zone"],true],paint:{"line-color":"#d100c8","line-width":6,"line-dasharray":[1,2]}});
    map.addLayer({id:"footprint",type:"line",source:"footprint",paint:{"line-color":"white","line-width":1}});
    map.addLayer({id:"sketch",type:"line",source:"sketch",paint:{"line-color":"#ffff00","line-width":3}});
    map.addLayer({id:"sketch-points",type:"circle",source:"sketch",filter:["==",["geometry-type"],"Point"],paint:{"circle-color":"#ffff00","circle-radius":5,"circle-stroke-color":"#111111","circle-stroke-width":1}});
    map.on("click", event => {
      if (busy || protectedBuilding || !$("overlays").checked) return;
      if ($("tool").value === "draw") {vertices.push(event.lngLat.toArray()); render();return;}
      if ($("tool").value !== "select") return;
      const hits = map.queryRenderedFeatures(event.point,{layers:["zones-fill"]});
      if (hits.length) selected = Number(hits[0].properties.zone_index);
      if (!Number.isInteger(selected)) selected = 0;
      material = features[selected]?.properties["roof:material"] || material; render();
    });
    const surface = map.getCanvas();
    const pointOf = event => {
      const rect = surface.getBoundingClientRect();
      return [event.clientX - rect.left, event.clientY - rect.top];
    };
    surface.addEventListener("pointerdown", event => {
      if (busy || protectedBuilding || !$("overlays").checked || $("tool").value !== "cut"
          || event.button !== 0 || event.isPrimary === false || start) return;
      event.preventDefault();
      const point = pointOf(event), from = map.unproject(point).toArray();
      start={id:event.pointerId,from,to:from,point};surface.setPointerCapture(event.pointerId);render();
    }, {capture:true,passive:false});
    surface.addEventListener("pointermove", event => {
      if (!start || start.id !== event.pointerId) return;
      event.preventDefault();start.to=map.unproject(pointOf(event)).toArray();render();
    }, {capture:true,passive:false});
    for (const type of ["pointercancel","lostpointercapture"]) surface.addEventListener(type,event=>{
      if (start?.id === event.pointerId) cancelCut();
    });
    surface.addEventListener("pointerup", event => {
      if (!start || start.id !== event.pointerId) return;
      event.preventDefault();
      const {from,point}=start, end=map.unproject(pointOf(event)).toArray();cancelCut();
      const released=pointOf(event);
      if (Math.hypot(released[0]-point[0],released[1]-point[1]) < 6) {say("Drag a line through the selected zone to cut it.");return;}
      run(async () => {
        const geometry={type:"LineString",coordinates:[from,end]};
        const target=features[selected];
        let next;
        // Reuse the existing cut helper only for a convex ring without holes; server checks conservation.
        if (target?.geometry.type === "Polygon" && target.geometry.coordinates.length === 1) {
          const points=target.geometry.coordinates[0].map(p=>{const q=map.project(p);return [q.x,q.y];});
          const turns=points.slice(0,-1).map((p,i,a)=>{const q=a[(i+1)%a.length],r=a[(i+2)%a.length];return Math.sign((q[0]-p[0])*(r[1]-q[1])-(q[1]-p[1])*(r[0]-q[0]));}).filter(Boolean);
          if (new Set(turns).size === 1) {
            const screen=p=>{const q=map.project(p);return [q.x,q.y];};
            const rings=cutRing(points,screen(from),screen(end));
            if (rings.length) {
              next=features.flatMap((f,i)=>i===selected?rings.map(r=>({...structuredClone(f),geometry:{type:"Polygon",coordinates:[r.map(p=>map.unproject(p).toArray())]}})): [f]);
              try { await api("validate",{features:next.map(f=>({...f,properties:{...f.properties,"roof:material":f.properties["roof:material"] || material}}))}); }
              catch {next=null;}
            }
          }
        }
        if (!next) next=(await api("cut",{geometry,selected})).features;
        await change(next);
      });
    }, {capture:true,passive:false});
  }
  showOverlays(); $("opacity").oninput(); map.resize(); await load(nextIndex, nextQueue);
  $("queue-status").textContent = complete ? "All buildings are submitted or protected. Human review is separate; Reconnect checks for returned work." : "";
  await refreshQueuePanel(queueResponse);
}
document.addEventListener("keydown", event => {
  event.stopImmediatePropagation();
  if (event.target.matches("input,textarea,select,button,a")) return;
  if (event.key.toLowerCase() === "o" && !$("overlays").disabled) {event.preventDefault(); $("overlays").checked = !$("overlays").checked; showOverlays();}
  if (event.key.toLowerCase() === "f") {event.preventDefault(); button("fit").click();}
  if (event.key === "Enter") {event.preventDefault(); button("save").click();}
  const n=Number(event.key);
  if (n>=1 && n<=5) {event.preventDefault(); $("materials").children[n-1].click();}
  if (event.key === "Backspace" && vertices.length) {event.preventDefault(); button("point-undo").click();}
  if (event.key === "Escape") button("cancel").click();
  if ((event.ctrlKey || event.metaKey) && event.key === "z") {event.preventDefault();button("undo").click();}
},true);

button("retry").click();
