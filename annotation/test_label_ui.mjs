import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {cutRing} from "../mapswipe-locate-tutorials/docs/builder/cut-tools.js";

// Exercise the real editor against the DOM/map API it uses, without CDN or WebGL.
function editor(storage = new Map(), initialStates = {}) {
  class Element {
    constructor() {this.children=[];this.dataset={};this.style={};this.disabled=false;this.hidden=false;this.value="";this.listeners=new Map();this.capture=null;}
    append(...els) {this.children.push(...els);}
    prepend(el) {this.children.unshift(el);}
    setAttribute() {}
    replaceChildren(...els) {this.children=els;}
    focus() {}
    addEventListener(type,callback){this.listeners.set(type,callback);}
    emit(type,event){this.listeners.get(type)?.({button:0,isPrimary:true,preventDefault(){},...event});}
    getBoundingClientRect(){return {left:0,top:0};}
    setPointerCapture(id){this.capture=id;}
    hasPointerCapture(id){return this.capture===id;}
    releasePointerCapture(id){this.capture=null;this.emit("lostpointercapture",{pointerId:id});}
    matches() {return false;}
    click() {if(!this.disabled) return this.onclick?.();}
    querySelector(selector) {return elements.get(selector);}
    querySelectorAll(selector) {
      if(selector === "button, select") return [...actions.values(),...materials.children,tool];
      return [];
    }
  }
  const elements=new Map(), actions=new Map();
  for(const action of ["retry","previous","next","skip","undo","export","save","finish","cancel","unfinished","fit","examples","backup","restore","point-undo","queue-refresh"]) {
    const el=new Element();actions.set(action,el);elements.set(`[data-action="${action}"]`,el);
  }
  for(const id of ["title","materials","tool","message","map","reason","unfinished","save-state","overlays","opacity","opacity-value","correction","examples","examples-status","queue-status","backup-file","drawing-status","queue-filter","queue-count","tasks"]) elements.set(`#guided-${id}`,new Element());
  const materials=elements.get("#guided-materials"),tool=elements.get("#guided-tool");tool.value="select";
  elements.get("#guided-overlays").checked=true;
  elements.get("#guided-opacity").value="25";
  const keyHandlers=[];
  const main=new Element(),body=new Element();
  const document={createElement:()=>new Element(),body,querySelector:()=>main,
    getElementById:()=>({value:"https://imagery/{z}/{x}/{y}.png"}),addEventListener(type,callback){if(type==="keydown")keyHandlers.push(callback);}};
  const footprint={type:"Polygon",coordinates:[[[85.32,27.77],[85.321,27.77],[85.321,27.771],[85.32,27.771],[85.32,27.77]]]};
  const downloads=[];
  class DownloadURL extends URL {
    static createObjectURL(blob) {downloads.push(blob);return "blob:download";}
    static revokeObjectURL() {}
  }
  const saved=[],server=new Map();let fail=false,protectedBuilding=false,storageFails=false,correctionRequest=null,exampleFailure=false;
  let updateHook=null;
  let exampleData={},states=initialStates,queueIds=[1,2],queueFailure=false,loadFailure=null,readFailure=null,progressFailure=null;
  const layouts=new Map(),paints=new Map(),mapHandlers=new Map();let fits=0,surface,panEnabled=true,zoomEnabled=true;
  class MapView {
    constructor(){surface=new Element();this.sources=new Map();this.doubleClickZoom={disable(){}};this.dragPan={disable(){panEnabled=false;},enable(){panEnabled=true;}};this.touchZoomRotate={disable(){zoomEnabled=false;},enable(){zoomEnabled=true;}};}
    once(event,callback){queueMicrotask(callback);}
    on(type,callback){mapHandlers.set(type,callback);}
    getCanvas(){return surface;}
    project(point){return {x:(point[0]-85.32)*1e5,y:(point[1]-27.77)*1e5};}
    unproject(point){return {toArray:()=>[85.32+point[0]/1e5,27.77+point[1]/1e5]};}
    addSource(id){this.sources.set(id,{data:null,setData(data){this.data=data;}});}
    getSource(id){return this.sources.get(id);}
    addLayer() {}
    fitBounds() {fits++;}
    setLayoutProperty(layer,property,value) {layouts.set(`${layer}:${property}`,value);}
    setPaintProperty(layer,property,value) {paints.set(`${layer}:${property}`,value);}
    resize() {}
  }
  class Bounds {extend(){}}
  const context=vm.createContext({document,window:{ROOF_LABEL_CONFIG:{endpoint:"/api/guided",imagery:"https://imagery/{z}/{x}/{y}.png"},location:{href:"http://review/label"}},localStorage:{getItem:()=>null},
    maplibregl:{Map:MapView,LngLatBounds:Bounds},structuredClone,console,setTimeout,Blob,URL:DownloadURL,cutRing,
    entries:async()=>structuredClone([...storage.entries()]),
    update:async(key,callback)=>{if(storageFails)throw new Error("Storage full");updateHook?.(key);storage.set(key,callback(storage.get(key)));},
    get:async key=>{if(key===readFailure)throw new Error("Draft read failed");return structuredClone(storage.get(key));},set:async(key,value)=>{if(key.endsWith(":progress") && value.building_id===progressFailure)throw new Error("Progress write failed");if(storageFails)throw new Error("Storage full");storage.set(key,structuredClone(value));},
    fetch:async(url,request)=>{
      if (!request) return {ok:!exampleFailure,json:async()=>exampleFailure?{error:"Server unavailable"}:exampleData};
      const data=JSON.parse(request.body);let response,ok=true;
      if(data.operation==="queue") {ok=!queueFailure;response=queueFailure?{error:"Queue offline"}:{buildings:queueIds,states,returned:correctionRequest ? [1] : []};}
      else if(data.operation==="load") {if(data.building_id===loadFailure){ok=false;response={error:"Load failed"};}else response={footprint,protected:protectedBuilding,submitted:states[data.building_id]==="waiting",correction:correctionRequest,features:server.get(data.building_id)||[]};}
      else if(data.operation==="validate_draft") {ok=data.features.every(f=>f.properties.building_id===data.building_id && Array.isArray(f.geometry.coordinates));response=ok?{ok:true}:{error:"Invalid draft geometry"};}
      else if(data.operation==="validate") {
        ok=data.features.every(f=>f.properties["roof:material"]);response=ok?{ok:true}:{error:"Every piece needs a roof material"};
      } else if(data.operation==="save") {
        if(fail){ok=false;response={error:"save failed"};}else {saved.push(data);server.set(data.building_id,data.features);correctionRequest=null;response={ok:true};}
      }
      return {ok,json:async()=>response};
    }});
  const source=fs.readFileSync(new URL("./label.js",import.meta.url),"utf8").replace(/^import .*;\n/gm,"");
  vm.runInContext(source+"\nglobalThis.inspect=()=>({index,features,undo,valid,busy,protectedBuilding,reason,submitted,selected, rendered:map?.getSource('zones')?.data,sketch:map?.getSource('sketch')?.data,vertices,start});",context);
  const settle=async()=>{for(let i=0;i<30;i++) await new Promise(resolve=>setImmediate(resolve));assert.equal(context.inspect().busy,false);};
  return {launch:actions.get("retry"),actions,materials,tool,reason:elements.get("#guided-reason"),unfinished:elements.get("#guided-unfinished"),message:elements.get("#guided-message"),settle,inspect:context.inspect,storage,saved,downloads,layouts,paints,fits:()=>fits,
    overlays:elements.get("#guided-overlays"),opacity:elements.get("#guided-opacity"),saveState:elements.get("#guided-save-state"),title:elements.get("#guided-title"),
    surface:()=>surface,panEnabled:()=>panEnabled,zoomEnabled:()=>zoomEnabled,clickMap:(x,y)=>mapHandlers.get("click")({lngLat:{toArray:()=>[85.32+x/1e5,27.77+y/1e5]}}),failStorage:value=>{storageFails=value;},key:key=>keyHandlers.forEach(callback=>callback({key,target:{matches:()=>false},preventDefault(){},stopImmediatePropagation(){}})),
    returnForCorrection:value=>{correctionRequest=value;},correctionText:elements.get("#guided-correction"),backupFile:elements.get("#guided-backup-file"),beforeUpdate:callback=>{updateHook=callback;},queueStates:value=>{states=value;},queueFilter:elements.get("#guided-queue-filter"),taskList:elements.get("#guided-tasks"),queueCount:elements.get("#guided-queue-count"),queueFailure:value=>{queueFailure=value;},queueIds:value=>{queueIds=value;},failLoad:value=>{loadFailure=value;},failRead:value=>{readFailure=value;},failProgress:value=>{progressFailure=value;},queueStatus:elements.get("#guided-queue-status"),examplesData:value=>{exampleData=value;},examplesFailure:value=>{exampleFailure=value;},examplesView:elements.get("#guided-examples"),examplesStatus:elements.get("#guided-examples-status"),failSave:value=>{fail=value;},protect:value=>{protectedBuilding=value;}};
}

test("draft recovery, undo, skip, failed saves, retry and acknowledged advance", async()=>{
  const e=editor();await e.settle();
  assert.equal(e.inspect().features[0].properties["roof:material"],null);
  assert.equal(e.actions.get("save").disabled,true);
  e.materials.children[0].click();await e.settle();
  assert.equal(e.actions.get("save").disabled,false);
  e.materials.children[1].click();await e.settle();
  e.actions.get("undo").click();await e.settle();
  assert.equal(e.inspect().features[0].properties["roof:material"],"cgi");
  e.actions.get("next").click();await e.settle();assert.equal(e.inspect().index,1);
  e.actions.get("previous").click();await e.settle();
  assert.equal(e.inspect().features[0].properties["roof:material"],"cgi");
  const reopened=editor(e.storage);reopened.launch.click();await reopened.settle();
  assert.equal(reopened.inspect().features[0].properties["roof:material"],"cgi");
  reopened.failSave(true);reopened.actions.get("save").click();await reopened.settle();
  assert.equal(reopened.inspect().index,0);assert.equal(reopened.saved.length,0);
  reopened.failSave(false);reopened.actions.get("save").click();await reopened.settle();
  assert.equal(reopened.saved.length,1);assert.equal(reopened.saved[0].building_id,1);
  assert.equal(reopened.inspect().index,1);
});

test("protected buildings ignore local drafts and disable editing",async()=>{
  const e=editor();e.launch.click();await e.settle();e.materials.children[0].click();await e.settle();
  e.protect(true);e.actions.get("next").click();await e.settle();
  assert.equal(e.inspect().protectedBuilding,true);
  assert.equal(e.materials.children[0].disabled,true);assert.equal(e.actions.get("save").disabled,true);
});


test("standalone page loads only the manual editor and calls its own service", () => {
  const html=fs.readFileSync(new URL("./label.html",import.meta.url),"utf8");
  assert.match(html, /endpoint: "\/api\/guided"/);
  assert.match(html, /src="\/label\/editor.js"/);
  assert.doesNotMatch(html, /boxes\.js|transformers|LABEL_SYNC_URL|setup-card/);
  const source=fs.readFileSync(new URL("./label.js",import.meta.url),"utf8");
  assert.doesNotMatch(source, /imagery-override|tile-template|labelSyncUrl|Exit guided mode/);
});


test("skip requires a reason, retains uncertainty, and prevents completed submission", async () => {
  const e=editor();await e.settle();
  e.actions.get("skip").click();await e.settle();
  assert.equal(e.inspect().index,0);assert.match(e.message.textContent,/Choose a reason/);
  e.materials.children[0].click();await e.settle();
  e.reason.value="shadow";e.reason.onchange();await e.settle();
  assert.equal(e.actions.get("save").disabled,true);
  assert.equal(e.inspect().features[0].properties["roof:material"],"cgi");
  e.actions.get("skip").click();await e.settle();assert.equal(e.inspect().index,1);
  e.actions.get("previous").click();await e.settle();
  assert.equal(e.inspect().reason,"shadow");assert.equal(e.reason.value,"shadow");
  assert.equal(e.saved.length,0);
  e.reason.value="";e.reason.onchange();await e.settle();
  assert.equal(e.actions.get("save").disabled,false);
});

test("reopen resumes last building; submitted final building returns to an unfinished draft",async()=>{
  const e=editor();await e.settle();e.actions.get("next").click();await e.settle();
  const reopened=editor(e.storage);await reopened.settle();assert.equal(reopened.inspect().index,1);
  reopened.materials.children[1].click();await reopened.settle();
  reopened.actions.get("save").click();await reopened.settle();
  assert.equal(reopened.storage.get("guided:http://review/api/guided:2").submitted,true);
  assert.equal(reopened.inspect().index,0);
  const resumed=editor(e.storage);await resumed.settle();assert.equal(resumed.inspect().index,0);
  assert.equal(resumed.inspect().features[0].properties["roof:material"],null);
});

test("unfinished zones are counted, highlighted and selectable",async()=>{
  const e=editor();await e.settle();
  assert.equal(e.unfinished.textContent,"1 of 1 zones unclassified");
  assert.equal(e.inspect().rendered.features[0].properties.unfinished,true);
  assert.equal(e.actions.get("unfinished").disabled,false);
  e.actions.get("unfinished").click();
  assert.equal(e.inspect().selected,0);
  e.materials.children[0].click();await e.settle();
  assert.equal(e.unfinished.textContent,"0 of 1 zones unclassified");
  assert.equal(e.actions.get("unfinished").disabled,true);
  assert.equal(e.inspect().rendered.features[0].properties.unfinished,false);
});


test("uncertain exports preserve material values and carry a separate reason",async()=>{
  const e=editor();await e.settle();
  e.materials.children[4].click();await e.settle();
  e.reason.value="uncertain_material";e.reason.onchange();await e.settle();
  e.actions.get("export").click();
  const exported=JSON.parse(await e.downloads[0].text());
  assert.equal(exported.annotation_status,"uncertain_draft");
  assert.equal(exported.uncertainty_reason,"uncertain_material");
  assert.equal(exported.features[0].properties["roof:material"],"other");
  assert.equal(exported.building_id,1);assert.equal(e.saved.length,0);
});

test("unfinished selection cycles across unclassified pieces",async()=>{
  const geometry={type:"Polygon",coordinates:[[[85.32,27.77],[85.321,27.77],[85.321,27.771],[85.32,27.77]]]};
  const features=[null,"cgi",null].map(material=>({type:"Feature",geometry,properties:{building_id:1,"roof:material":material}}));
  const storage=new Map([["guided:http://review/api/guided:1",{features,undo:[]}]]);
  const e=editor(storage);await e.settle();
  assert.equal(e.unfinished.textContent,"2 of 3 zones unclassified");
  e.actions.get("unfinished").click();assert.equal(e.inspect().selected,2);
  e.actions.get("unfinished").click();assert.equal(e.inspect().selected,0);
});


test("overlay and opacity controls preserve labels and fit the building",async()=>{
  const e=editor();await e.settle();
  e.materials.children[0].click();await e.settle();
  const before=JSON.stringify(e.inspect().features),fits=e.fits();
  e.overlays.checked=false;e.overlays.onchange();
  assert.equal(e.layouts.get("zones-fill:visibility"),"none");
  assert.equal(e.layouts.get("footprint:visibility"),"none");
  assert.equal(e.materials.children[0].disabled,true);
  assert.equal(e.tool.disabled,true);assert.equal(e.opacity.disabled,true);
  e.key("o");assert.equal(e.layouts.get("zones-fill:visibility"),"visible");
  e.opacity.value="60";e.opacity.oninput();
  assert.equal(e.paints.get("zones-fill:fill-opacity"),0.6);
  e.key("f");assert.equal(e.fits(),fits+1);
  assert.equal(JSON.stringify(e.inspect().features),before);
});

test("save status distinguishes local drafts, failed submission and acknowledged completion",async()=>{
  const e=editor();await e.settle();
  assert.match(e.saveState.textContent,/New building/);
  e.materials.children[0].click();await e.settle();
  assert.match(e.saveState.textContent,/Draft saved in this browser/);
  e.failSave(true);e.key("Enter");await e.settle();
  assert.match(e.saveState.textContent,/Submission failed/);
  assert.equal(e.inspect().index,0);
  assert.match(e.title.textContent,/0 submitted this session/);
  e.failSave(false);e.key("Enter");await e.settle();
  assert.equal(e.inspect().index,1);assert.match(e.title.textContent,/1 submitted this session/);
  e.materials.children[1].click();await e.settle();e.key("Enter");await e.settle();
  assert.match(e.saveState.textContent,/Waiting for human review/);
  assert.equal(e.saved.length,2);
});

test("failed browser persistence retains edits and blocks advance",async()=>{
  const e=editor();await e.settle();e.failStorage(true);
  e.materials.children[0].click();await e.settle();
  assert.match(e.saveState.textContent,/Browser save failed/);
  assert.equal(e.inspect().features[0].properties["roof:material"],"cgi");
  assert.equal(e.actions.get("save").disabled,true);
  e.actions.get("next").click();await e.settle();assert.equal(e.inspect().index,0);
  e.failStorage(false);e.materials.children[0].click();await e.settle();
  assert.equal(e.actions.get("save").disabled,false);
});


test("review returns override submitted local drafts and send the current correction token",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  e.actions.get("save").click();await e.settle();assert.equal(e.inspect().index,1);
  e.returnForCorrection({token:"return-v2",reason:"Use tile on the marked zone",reviewer:"reviewer",zone_ids:["zone"]});
  e.launch.click();await e.settle();assert.equal(e.inspect().index,0);
  assert.match(e.correctionText.textContent,/Use tile/);
  assert.equal(e.inspect().submitted,false);
  e.materials.children[2].click();await e.settle();e.actions.get("save").click();await e.settle();
  assert.equal(e.saved[1].correction_token,"return-v2");
  assert.equal(e.saved[1].features[0].properties["roof:material"],"tile");
});


test("reference guide handles missing examples, approved images and service failures without editing labels",async()=>{
  const e=editor();await e.settle();
  e.examplesData({cgi:[{building_id:12,reviewers:["human"],image:"/reference/12.png"}]});
  const before=JSON.stringify(e.inspect().features);
  await e.actions.get("examples").click();
  assert.equal(e.examplesView.children.length,5);
  const cgi=e.examplesView.children[0];
  assert.equal(cgi.children[1].children[0].src,"/reference/12.png");
  assert.match(cgi.children[1].children[1].textContent,/human/);
  assert.match(e.examplesView.children[1].children[1].textContent,/No suitable approved/);
  e.examplesFailure(true);await e.actions.get("examples").click();
  assert.match(e.examplesStatus.textContent,/Examples unavailable/);
  assert.equal(e.actions.get("examples").disabled,false);
  assert.equal(JSON.stringify(e.inspect().features),before);
});


test("failed target load, draft read and progress write preserve the active building and undo",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  const before=JSON.stringify(e.inspect().features),undo=e.inspect().undo.length;
  for (const failure of ["server","draft","progress"]) {
    e.failLoad(failure==="server"?2:null);
    e.failRead(failure==="draft"?"guided:http://review/api/guided:2":null);
    e.failProgress(failure==="progress"?2:null);
    e.actions.get("next").click();await e.settle();
    assert.equal(e.inspect().index,0);assert.equal(JSON.stringify(e.inspect().features),before);
    assert.equal(e.inspect().undo.length,undo);assert.equal(e.inspect().valid,true);
    e.actions.get("export").click();
    const exported=JSON.parse(await e.downloads.at(-1).text());
    assert.equal(exported.building_id,1);assert.equal(exported.features[0].properties.building_id,1);
  }
  e.failProgress(null);e.actions.get("next").click();await e.settle();assert.equal(e.inspect().index,1);
});

test("reconnect failures preserve queue identity and a completed queue has an explicit state",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  e.queueIds([2,1]);e.failLoad(2);e.failRead("guided:http://review/api/guided:progress");
  e.launch.click();await e.settle();assert.equal(e.inspect().index,0);
  assert.match(e.title.textContent,/Building 1/);
  e.actions.get("export").click();assert.equal(JSON.parse(await e.downloads.at(-1).text()).building_id,1);
  e.failRead(null);e.failLoad(null);e.queueIds([1,2]);
  e.queueStates({1:"waiting",2:"protected"});
  e.actions.get("save").click();await e.settle();
  assert.match(e.queueStatus.textContent,/All buildings are submitted or protected/);
  assert.equal(e.saved.length,1);
  e.materials.children[1].click();await e.settle();assert.equal(e.queueStatus.textContent,"");
});


test("server-confirmed pending work is shown as submitted even without local drafts",async()=>{
  const e=editor(new Map(),{1:"waiting",2:"waiting"});await e.settle();
  assert.match(e.queueStatus.textContent,/All buildings are submitted or protected/);
  assert.equal(e.inspect().submitted,true);
  assert.equal(e.actions.get("save").disabled,true);
});


async function downloadBackup(e) {
  e.actions.get("backup").click();await e.settle();
  return JSON.parse(await e.downloads.at(-1).text());
}
async function restore(e,data) {
  e.backupFile.files=[{text:async()=>JSON.stringify(data)}];
  e.backupFile.onchange();await e.settle();
}

test("session backup restores uncertainty drafts without restoring approval or undo",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  e.reason.value="shadow";e.reason.onchange();await e.settle();
  e.actions.get("skip").click();await e.settle();
  const backup=await downloadBackup(e);
  assert.equal(backup.drafts.length,2);
  assert.equal(backup.drafts[0].draft.reason,"shadow");assert.equal(backup.drafts[0].draft.undo.length,0);
  const restored=editor();await restored.settle();await restore(restored,backup);
  assert.equal(restored.inspect().features[0].properties["roof:material"],"cgi");
  assert.equal(restored.inspect().reason,"shadow");assert.equal(restored.saved.length,0);
  assert.equal(restored.storage.get("guided:http://review/api/guided:2").submitted,false);
  assert.match(restored.message.textContent,/Restored 2 drafts/);
});

test("restore keeps existing drafts including saves arriving during import",async()=>{
  const source=editor();await source.settle();source.materials.children[0].click();await source.settle();
  source.actions.get("next").click();await source.settle();const backup=await downloadBackup(source);
  const target=editor();await target.settle();target.materials.children[2].click();await target.settle();
  target.beforeUpdate(key=>{if(key.endsWith(":2"))target.storage.set(key,{features:[],reason:"return_later",submitted:false});});
  await restore(target,backup);
  assert.equal(target.inspect().features[0].properties["roof:material"],"tile");
  assert.equal(target.storage.get("guided:http://review/api/guided:2").reason,"return_later");
  assert.match(target.message.textContent,/kept 2 existing/);
});

test("malformed, foreign-service and out-of-plan backups leave existing drafts unchanged",async()=>{
  const source=editor();await source.settle();source.actions.get("next").click();await source.settle();
  const backup=await downloadBackup(source);
  const cases=[{...backup,service:"https://another/api/guided"},{...backup,version:99},
    {...backup,drafts:[...backup.drafts,backup.drafts[0]]},
    {...backup,drafts:[{building_id:999,draft:{...backup.drafts[0].draft,features:backup.drafts[0].draft.features.map(f=>({...f,properties:{...f.properties,building_id:999}}))}}]}];
  for(const data of cases){
    const target=editor();await target.settle();const before=JSON.stringify([...target.storage]);
    await restore(target,data);assert.equal(JSON.stringify([...target.storage]),before);
    assert.equal(target.saved.length,0);
  }
});

test("restore skips protected or superseded correction drafts and validates all new geometry first",async()=>{
  const source=editor();await source.settle();source.actions.get("next").click();await source.settle();
  const backup=await downloadBackup(source);
  const protectedTarget=editor();await protectedTarget.settle();protectedTarget.protect(true);
  await restore(protectedTarget,backup);assert.match(protectedTarget.message.textContent,/skipped 2 protected/);
  const stale=structuredClone(backup);stale.drafts[0].draft.correction_token="expired";
  const target=editor();await target.settle();await restore(target,stale);
  assert.equal(target.storage.has("guided:http://review/api/guided:1"),false);
  const bad=structuredClone(backup);bad.drafts[1].draft.features[0].geometry.coordinates=null;
  const invalid=editor();await invalid.settle();await restore(invalid,bad);
  assert.equal(invalid.storage.has("guided:http://review/api/guided:1"),false);
  assert.match(invalid.message.textContent,/Invalid draft geometry/);
});


test("partial restore storage failure keeps successful active import visible and is retryable",async()=>{
  const source=editor();await source.settle();source.materials.children[0].click();await source.settle();
  source.actions.get("next").click();await source.settle();const backup=await downloadBackup(source);
  const target=editor();await target.settle();
  target.beforeUpdate(key=>{if(key.endsWith(":1"))target.failStorage(true);});
  await restore(target,backup);
  assert.match(target.message.textContent,/1 drafts restored before storage failed/);
  assert.equal(target.inspect().features[0].properties["roof:material"],"cgi");
  assert.equal(target.storage.get("guided:http://review/api/guided:1").features[0].properties["roof:material"],"cgi");
  target.failStorage(false);target.beforeUpdate(null);await restore(target,backup);
  assert.equal(target.storage.has("guided:http://review/api/guided:2"),true);
  assert.equal(target.saved.length,0);
});


test("backup includes in-memory edits when browser writes are failing",async()=>{
  const e=editor();await e.settle();e.failStorage(true);
  e.materials.children[3].click();await e.settle();
  const backup=await downloadBackup(e);
  assert.equal(backup.drafts[0].draft.features[0].properties["roof:material"],"thatch");
  assert.equal(e.saved.length,0);
});


test("mouse, touch and pen cuts use capture, show a preview and conserve undo",async()=>{
  for(const pointerType of ["mouse","touch","pen"]){
    const e=editor();await e.settle();e.tool.value="cut";e.tool.onchange();
    assert.equal(e.panEnabled(),false);assert.equal(e.zoomEnabled(),false);
    const canvas=e.surface();
    canvas.emit("pointerdown",{pointerType,pointerId:7,clientX:50,clientY:-10});
    assert.equal(canvas.capture,7);
    canvas.emit("pointermove",{pointerId:7,clientX:50,clientY:110});
    assert.equal(e.inspect().sketch.features[0].geometry.type,"LineString");
    canvas.emit("pointerup",{pointerId:7,clientX:50,clientY:110});await e.settle();
    assert.equal(canvas.capture,null);assert.equal(e.inspect().features.length,2);
    e.actions.get("undo").click();await e.settle();assert.equal(e.inspect().features.length,1);
    e.tool.value="select";e.tool.onchange();assert.equal(e.panEnabled(),true);assert.equal(e.zoomEnabled(),true);
  }
});

test("cancelled cuts, stray pointers and tiny drags never alter geometry",async()=>{
  const e=editor();await e.settle();e.tool.value="cut";e.tool.onchange();const canvas=e.surface();
  const before=JSON.stringify(e.inspect().features);
  canvas.emit("pointerdown",{pointerId:2,isPrimary:false,clientX:50,clientY:-10});assert.equal(canvas.capture,null);
  canvas.emit("pointerdown",{pointerId:1,clientX:50,clientY:-10});
  canvas.emit("pointerup",{pointerId:99,clientX:50,clientY:110});assert.equal(canvas.capture,1);
  canvas.emit("pointercancel",{pointerId:1});assert.equal(canvas.capture,null);
  canvas.emit("pointerdown",{pointerId:3,clientX:50,clientY:-10});e.key("Escape");assert.equal(canvas.capture,null);
  canvas.emit("pointerdown",{pointerId:4,clientX:50,clientY:-10});canvas.emit("lostpointercapture",{pointerId:4});assert.equal(e.inspect().start,null);
  canvas.emit("pointerdown",{pointerId:5,clientX:50,clientY:50});canvas.emit("pointerup",{pointerId:5,clientX:51,clientY:51});await e.settle();
  assert.equal(JSON.stringify(e.inspect().features),before);
  assert.equal(e.inspect().undo.length,0);
});

test("polygon vertices are visible and can be removed one at a time",async()=>{
  const e=editor();await e.settle();e.tool.value="draw";e.tool.onchange();
  e.clickMap(10,10);assert.equal(e.inspect().sketch.features[0].geometry.type,"Point");
  e.clickMap(80,10);e.clickMap(80,80);assert.equal(e.actions.get("finish").disabled,false);
  e.actions.get("point-undo").click();assert.equal(e.inspect().vertices.length,2);assert.equal(e.actions.get("finish").disabled,true);
  e.key("Backspace");assert.equal(e.inspect().vertices.length,1);
  e.key("Escape");assert.equal(e.inspect().vertices.length,0);assert.equal(e.actions.get("point-undo").disabled,true);
  assert.equal(e.inspect().features.length,1);assert.equal(e.inspect().undo.length,0);
});


test("queue panel filters uncertain drafts, submissions, protected and returned buildings",async()=>{
  const e=editor();await e.settle();e.queueIds([1,2,3,4,5]);
  e.queueStates({1:"returned",2:"protected",3:"waiting",4:"open",5:"open"});
  e.storage.set("guided:http://review/api/guided:5",{features:[],reason:"shadow",submitted:false});
  e.actions.get("queue-refresh").click();await e.settle();
  assert.equal(e.taskList.children.length,5);assert.match(e.queueCount.textContent,/5 buildings/);
  const expected={returned:"Building 1",protected:"Building 2",waiting:"Building 3",open:"Building 4",uncertain:"Building 5"};
  for(const [filter,text] of Object.entries(expected)){
    e.queueFilter.value=filter;e.queueFilter.onchange();assert.equal(e.taskList.children.length,1);
    assert.match(e.taskList.children[0].children[0].textContent,new RegExp(text));
  }
  assert.match(e.taskList.children[0].children[0].textContent,/shadow or obstruction/);
});

test("queue jumps save the active draft first and failed jumps preserve building identity",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  assert.equal(e.taskList.children[0].children[0].disabled,true);
  e.failLoad(2);e.taskList.children[1].children[0].click();await e.settle();
  assert.equal(e.inspect().index,0);assert.equal(e.inspect().features[0].properties.building_id,1);
  assert.equal(e.storage.get("guided:http://review/api/guided:1").features[0].properties["roof:material"],"cgi");
  e.failLoad(null);e.taskList.children[1].children[0].click();await e.settle();
  assert.equal(e.inspect().index,1);assert.equal(e.inspect().features[0].properties.building_id,2);
});

test("queue refresh failure and empty filters leave the active draft usable",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  const before=JSON.stringify(e.inspect().features);
  e.queueFilter.value="uncertain";e.queueFilter.onchange();assert.equal(e.taskList.children.length,0);
  assert.match(e.queueCount.textContent,/No buildings match/);
  e.queueFailure(true);e.actions.get("queue-refresh").click();await e.settle();
  assert.match(e.queueCount.textContent,/Queue unavailable/);
  assert.equal(JSON.stringify(e.inspect().features),before);assert.equal(e.actions.get("save").disabled,false);
});


test("unfinished sketches block queue jumps and submission until finished or cancelled",async()=>{
  const e=editor();await e.settle();e.materials.children[0].click();await e.settle();
  e.tool.value="draw";e.tool.onchange();e.clickMap(10,10);
  assert.equal(e.taskList.children[1].children[0].disabled,true);
  assert.equal(e.actions.get("next").disabled,true);assert.equal(e.actions.get("save").disabled,true);
  e.taskList.children[1].children[0].click();await e.settle();assert.equal(e.inspect().index,0);
  assert.equal(e.inspect().vertices.length,1);
  e.key("Escape");assert.equal(e.taskList.children[1].children[0].disabled,false);
  assert.equal(e.actions.get("save").disabled,false);
});
