"""Exercise JS queue/lifetime/preferences without starting models or touching a library."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def run_js(modules, script):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime required")
    setup = """
const assert=require('node:assert/strict');
const prefs={};
const PaperLoom={alive:true,windows:new Map(),pref:(key,fallback)=>prefs[key]??fallback,setPref:(key,value)=>prefs[key]=value,
  serviceURL:()=> 'http://127.0.0.1:8765',language:()=> 'zh',ReaderUI:{states:new Map(),applyOptions:async()=>{}},
  Editing:{jobs:new Map()},Store:{key:s=>s.id,set:()=>{}},UI:{refreshTasks:()=>{}}};
const Zotero={Promise:{delay:async()=>{}},getMainWindow:()=>null};
"""
    source = setup + "\n".join((ROOT / "zotero/modules" / (name+".js")).read_text(encoding="utf-8")
                               for name in ["localization", *modules])
    process = subprocess.run([node,"-"],input=source+"\n(async()=>{\n"+script+"\nconsole.log('runtime-test-complete');})().catch(e=>{console.error(e);process.exitCode=1;});",
                             text=True,encoding="utf-8",capture_output=True,timeout=30)
    assert process.returncode == 0, process.stderr
    assert "runtime-test-complete" in process.stdout, "An awaited task never completed"


def test_only_local_default_displays_start_stop_in_toolbar_and_tools():
    run_js(["recognition", "service", "local-ocr-control", "ui"], """
PaperLoom.config = {unified:true};
const nodes = new Map();
const doc = {getElementById(id) {
  if (!nodes.has(id)) nodes.set(id, {dataset:{},removeAttribute(){}});
  return nodes.get(id);
}};
PaperLoom.windows.set({document:doc}, []);
const button = doc.getElementById("paperloom-start-service");
const menu = doc.getElementById("paperloom-local-ocr-control");
for (const mode of ["layout", "cloud", "mineru", "mineru-local", "local", "layout"]) {
  prefs.recognitionMode = mode;
  PaperLoom.UI.refreshService();
  assert.equal(button.hidden, mode !== "local");
  assert.equal(menu.hidden, mode !== "local");
  if (!button.hidden) {
    assert.equal(button.textContent, "预热本地 OCR");
    assert.equal(button.dataset.phase, PaperLoom.LocalOCR.state.phase);
  }
}
""")


def test_manual_prewarm_waits_for_first_use_then_respects_the_entire_local_queue():
    run_js(["service", "local-ocr-control", "tasks"], """
const control = PaperLoom.LocalOCRControl, local = PaperLoom.LocalOCR;
PaperLoom.UI.refreshService = () => {};
const timers = new Map();
globalThis.setTimeout = (fn, delay) => { const handle = {}; timers.set(handle,{fn,delay}); return handle; };
globalThis.clearTimeout = handle => timers.delete(handle);
let starts=0, stops=0, probes=0, ready;
local.ensure = async () => { if (!local.owned) starts++; local.owned=true; local.state={phase:"ready"}; };
local.stop = async () => { stops++; local.owned=false; local.state={phase:"stopped"}; };
PaperLoom.request = async () => { probes++; await new Promise(resolve => ready=resolve); };
const warming = control.prewarm({});
await Promise.resolve();
const a={}, b={};
control.reserve(b);
const active = control.begin(a);
ready(); await Promise.all([warming,active]);
assert.equal(starts,1); assert.equal(probes,1);
control.finish(a); assert.equal(timers.size,0);
await control.begin(b); control.finish(b);
assert.equal(timers.size,1);
const expiredEarly = [...timers.values()][0];
assert.equal(expiredEarly.delay,300000);
const c={}; control.reserve(c); expiredEarly.fn(); assert.equal(stops,0);
await control.begin(c); prefs.localOCRIdleMinutes=2; control.finish(c);
const timer = [...timers.values()][0]; assert.equal(timer.delay,120000);
timer.fn(); await control.closing; assert.equal(stops,1); assert.equal(timers.size,0);
PaperLoom.request=async()=>{};
await control.prewarm({});
assert.equal(starts,2); assert.equal(timers.size,0);
await control.stop(); assert.equal(stops,2);
local.owned=false; local.state={phase:"ready"}; control.used=true; control.schedule();
assert.equal(timers.size,0); assert.equal(control.status()[0],"断开本地 OCR");
""")


def test_cancel_startup_before_a_lease_exists_and_allow_a_new_start():
    run_js(["service"], """
const local=PaperLoom.LocalOCR;
PaperLoom.config={unified:true}; PaperLoom.UI.refreshService=()=>{};
let releaseCheck, calls=0;
local.runtime={}; local.configuredURL=()=>"http://127.0.0.1:8765";
local.online=async()=>{if (++calls===1) return new Promise(resolve=>releaseCheck=resolve); return true;};
local.python=()=>assert.fail("cancelled launch must not spawn");
const first=local.ensure(); const checked=assert.rejects(first,/取消/);
const stopping=local.stop({force:true,disconnect:true});
const next=local.ensure();
releaseCheck(true); await checked; await stopping; await next;
assert.equal(calls,2); assert.equal(local.state.phase,"ready"); assert.equal(local.instance,null);
await local.stop({force:true,disconnect:true}); assert.equal(local.state.phase,"stopped");
""")


def test_manual_stop_only_cancels_work_that_still_needs_local_ocr():
    run_js(["recognition","service","local-ocr-control","tasks"], """
const pl=PaperLoom, ctl=pl.LocalOCRControl, tasks=pl.Tasks;
pl.config={unified:true}; pl.UI.refreshService=()=>{};
pl.Store.get=source=>source.id===2?{ocr:{attachmentID:20}}:null;
const state=[]; pl.Store.set=(source,kind,status)=>state.push([source.id,kind,status.state]);
tasks.drain=()=>{};
const promises=[["ocr","local",1],["translate","local",2],["ocr","layout",3],["title","",4],["translate","local",5]]
  .map(([kind,mode,id])=>tasks.enqueue({id},kind,null,{mode}).catch(e=>e));
pl.LocalOCR.stop=async()=>{};
await ctl.stop();
assert.deepEqual(tasks.queue.map(t=>t.source.id),[2,3,4]);
assert.equal(ctl.reservations.size,0);
assert.match((await promises[0]).message,/手动停止/);
assert.match((await promises[4]).message,/手动停止/);
assert(state.some(([id,kind,value])=>id===1&&kind==="ocr"&&value==="failed"));
""")


def test_attachment_grouping_deduplicates_requests_and_rejects_ambiguous_links():
    run_js(["attachment-groups"], """
const groups = PaperLoom.AttachmentGroups;
PaperLoom.Store.key = source => `${source.libraryID}/${source.key}`;
PaperLoom.tags = item => item.tags;
const source = {id: 1, libraryID: 4, key: "SOURCE42", isAttachment: () => true, attachmentContentType: "application/pdf"};
const result = {...source, id: 2, attachmentContentType: "text/html", tags: ["paperloom:ocr", "paperloom:pdf:SOURCE42"]};
assert.equal(groups.sourceKey(result), source.key);
assert.equal(groups.sourceKey({...result, tags: [...result.tags, "paperloom:pdf:DIFFER42"]}), null);
assert.equal(groups.sourceKey({...source, tags: result.tags}), null);
assert.equal(groups.sourceKey({...result, deleted: true}), null);
let calls = 0;
groups.group = async id => {
  calls++;
  if (calls === 1) throw new Error("simulated database failure");
  return id + 100;
};
await assert.rejects(groups.ensure(source), /simulated database failure/);
assert.deepEqual(await Promise.all([groups.ensure(source), groups.ensure(source)]), [101, 101]);
assert.equal(calls, 2);
await Promise.all([groups.ensure(source), groups.ensure({...source, id: 3, libraryID: 5})]);
assert.equal(calls, 4);
""")


def test_completed_paper_translates_while_next_ocr_is_still_running():
    run_js(["tasks"], """
const tasks=PaperLoom.Tasks, a={id:1}, b={id:2};
let finishB;const blockedB=new Promise(resolve=>finishB=resolve);
let startedB=false, translated=false, submissions=0;
tasks.fingerprint=async source=>({hash:`pdf-${source.id}`});
tasks.ocrCore=async task=>{
  if(task.kind==='ocr') { submissions++;if(task.source===b){startedB=true;await blockedB;} }
  return {documentID:`doc-${task.source.id}`};
};
PaperLoom.Store.saved=async()=>null;PaperLoom.Store.get=()=>({});PaperLoom.Store.flush=async()=>{};
PaperLoom.Editing.stale=()=>false;PaperLoom.Service={ensure:async()=>{}};
PaperLoom.request=async(method,path)=>{
  if(path==='/api/settings')return {llm_base_url:'http://llm',llm_model:'test'};
  if(path.endsWith('/translations')){assert.ok(startedB);assert.equal(tasks.forSource(b).kind,'ocr');translated=true;return {id:'translated-a'};}
  return {};
};
PaperLoom.Artifacts={download:async(source,kind,hash,artifact)=>artifact};
const first=tasks.enqueue(a,'ocr'),second=tasks.enqueue(b,'ocr');
await first;assert.ok(startedB);
await tasks.enqueue(a,'translate');
assert.ok(translated);assert.equal(submissions,2);assert.equal(tasks.forSource(b).kind,'ocr');
finishB();await second;assert.equal(tasks.pending.size,0);assert.equal(tasks.running.length,0);
""")


def test_independent_lanes_serialize_each_kind_and_lock_only_the_same_pdf():
    run_js(["tasks"], """
const tasks=PaperLoom.Tasks,a={id:1},b={id:2},events=[];
const gates={};const counts={ocr:0,translate:0},max={ocr:0,translate:0};
const run=async task=>{
  const key=`${task.kind}${task.source.id}`;events.push(key);counts[task.kind]++;
  max[task.kind]=Math.max(max[task.kind],counts[task.kind]);
  await new Promise(resolve=>gates[key]=resolve);counts[task.kind]--;return {};
};tasks.ocrCore=run;tasks.translateCore=run;
const translateA=tasks.enqueue(a,'translate');
const ocrA=tasks.enqueue(a,'ocr',null,{force:true});
const ocrB=tasks.enqueue(b,'ocr');const translateB=tasks.enqueue(b,'translate');
assert.deepEqual(events,['translate1','ocr2']);
gates.ocr2();await ocrB;
assert.deepEqual(events,['translate1','ocr2']);
gates.translate1();await translateA;
assert.deepEqual(events,['translate1','ocr2','ocr1','translate2']);
gates.translate2();gates.ocr1();await Promise.all([ocrA,translateB]);
assert.deepEqual(max,{ocr:1,translate:1});assert.equal(tasks.pending.size,0);
""")


def test_translation_waits_for_its_own_ocr_but_not_an_unrelated_pdf():
    run_js(["tasks"], """
const tasks=PaperLoom.Tasks,a={id:1},b={id:2};let finishOCR,translatedA=false;
tasks.ocrCore=async()=>{await new Promise(resolve=>finishOCR=resolve);return {};};
tasks.translateCore=async task=>{if(task.source===a)translatedA=true;return {};};
const ocr=tasks.enqueue(a,'ocr');const waiting=tasks.enqueue(a,'translate');
await tasks.enqueue(b,'translate');assert.equal(translatedA,false);
finishOCR();await Promise.all([ocr,waiting]);assert.ok(translatedA);
assert.equal(tasks.pending.size,0);
""")


def test_translation_respects_a_queued_reocr_of_the_same_pdf():
    run_js(["tasks"], """
const tasks=PaperLoom.Tasks,a={id:1},b={id:2},events=[];const gates={};
tasks.ocrCore=async task=>{events.push(`ocr${task.source.id}`);await new Promise(resolve=>gates[task.source.id]=resolve);return {};};
tasks.translateCore=async task=>{events.push(`translate${task.source.id}`);return {};};
const ocrB=tasks.enqueue(b,'ocr'),ocrA=tasks.enqueue(a,'ocr',null,{force:true}),translation=tasks.enqueue(a,'translate');
assert.deepEqual(events,['ocr2']);
gates[2]();await ocrB;assert.deepEqual(events,['ocr2','ocr1']);
gates[1]();await Promise.all([ocrA,translation]);
assert.deepEqual(events,['ocr2','ocr1','translate1']);
""")


@pytest.mark.parametrize("cancel_kind", ["ocr", "translate"])
def test_cancel_one_lane_does_not_stop_shared_service_or_other_lane(cancel_kind):
    run_js(["tasks"], """
const tasks=PaperLoom.Tasks,a={id:1},b={id:2};const gates={};let cancelledJob;
const run=async task=>{
  if(task.kind==='ocr')task.jobID='ocr-b';
  await new Promise((resolve,reject)=>{gates[task.kind]=resolve;task.xhr={abort:()=>reject(new Error('Aborted'))};});
  tasks.check(task);return {};
};tasks.ocrCore=run;tasks.translateCore=run;
PaperLoom.Service={owned:true,stop:async()=>{throw new Error('Shared service must stay alive');}};
PaperLoom.request=async(method,path)=>{cancelledJob=path;};
const translating=tasks.enqueue(a,'translate').then(()=>true,()=>false);
const recognizing=tasks.enqueue(b,'ocr').then(()=>true,()=>false);
const kind=CANCEL_KIND,other=kind==='ocr'?'translate':'ocr';
await tasks.cancel(task=>task.kind===kind,'cleared');
assert.equal(tasks.running.length,1);assert.equal(tasks.active.kind,other);
assert.equal(await(kind==='ocr'?recognizing:translating),false);
if(kind==='ocr')assert.equal(cancelledJob,'/api/jobs/ocr-b/cancel');
gates[other]();assert.equal(await(kind==='ocr'?translating:recognizing),true);
assert.equal(tasks.pending.size,0);
""".replace("CANCEL_KIND", json.dumps(cancel_kind)))


def test_status_reports_both_active_lanes_and_shutdown_aborts_both():
    run_js(["tasks", "ui"], """
const tasks=PaperLoom.Tasks;
PaperLoom.ReaderUI.refresh=()=>{};
const node={};PaperLoom.windows.set({document:{getElementById:()=>node}},[]);
const run=async task=>new Promise((resolve,reject)=>{task.xhr={abort:()=>reject(new Error('Aborted'))};});
tasks.ocrCore=run;tasks.translateCore=run;
const ocr=tasks.enqueue({id:1,getField:()=> 'OCR paper'},'ocr').catch(()=>{});
const translation=tasks.enqueue({id:2,getField:()=> 'Translation paper'},'translate').catch(()=>{});
PaperLoom.UI.refreshTasks();assert.ok(node.textContent.includes('OCR'));assert.ok(node.textContent.includes('翻译'));
assert.ok(node.title.includes('OCR paper'));assert.ok(node.title.includes('Translation paper'));
PaperLoom.alive=false;tasks.shutdown();await Promise.all([ocr,translation]);
assert.equal(tasks.running.length,0);assert.equal(tasks.pending.size,0);
""")


def test_owned_service_does_not_restart_on_probe_timeout_and_external_retries():
    run_js(["service"], """
const service=PaperLoom.Service;
service.state={phase:'ready'};service.owned=true;service.process={pid:123};service.instance='lease';service.readyURL=PaperLoom.serviceURL();
service.online=async()=>{throw new Error('No per-document probe allowed');};
service.start=async()=>{throw new Error('No model restart allowed');};
await service.ensure();await service.ensure();
service.owned=false;service.process=null;service.instance=null;service.lastReadyAt=0;
let probes=0;service.online=async()=>++probes>1;
await service.ensure();assert.equal(probes,2);await service.ensure();assert.equal(probes,2);
""")


def test_portable_plugin_discovers_installer_and_keeps_its_environment():
    run_js(["runtime"], """
PaperLoom.config={projectRoot:'',runtimeDirectory:'PaperTranslationMaster',defaultBackend:'local'};Zotero.isWin=true;
globalThis.Services={env:{get:()=>'/local'}};
globalThis.PathUtils={join:(...parts)=>parts.join('/'),isAbsolute:path=>path.startsWith('/')};
const data={schema:1,projectRoot:'/engine',pythonPath:'/python/python.exe',backend:'local',environment:{PAPERBRIDGE_WORKSPACE:'/data'}};
globalThis.IOUtils={exists:async()=>true,readJSON:async()=>data};
const discovered=await PaperLoom.Runtime.resolve();
assert.equal(discovered.projectRoot,'/engine');assert.equal(discovered.backend,'local');assert.ok(discovered.descriptor.endsWith('/runtime.json'));
PaperLoom.setPref('projectRoot','/engine');
const saved=await PaperLoom.Runtime.resolve();assert.equal(saved.pythonPath,data.pythonPath);assert.equal(saved.environment.PAPERBRIDGE_WORKSPACE,'/data');
PaperLoom.setPref('projectRoot','/manual');const manual=await PaperLoom.Runtime.resolve();
assert.equal(manual.projectRoot,'/manual');assert.equal(manual.descriptor,undefined);
data.schema=9;await assert.rejects(PaperLoom.Runtime.installed(),/安装信息/);
""")


def test_macos_plugin_prefers_application_support_and_can_reuse_legacy_runtime():
    run_js(["runtime"], r"""
Zotero.isMac = true;
PaperLoom.config = {unified: true};
globalThis.Services = {env: {get: name => ({HOME: '/Users/reader'})[name]}};
globalThis.PathUtils = {join: (...parts) => parts.join('/'), isAbsolute: path => path.startsWith('/')};
const name = 'PaperTranslationMasterUnified';
const path = `/Users/reader/Library/Application Support/${name}/runtime.json`;
const legacy = `/Users/reader/.local/share/${name}/runtime.json`;
const files = new Set([path, legacy, '/paper/runtime/scripts/zotero_service.py', '/paper/python/bin/python3']);
globalThis.IOUtils = {exists: async file => files.has(file), readJSON: async () => ({
  schema: 1, projectRoot: '/paper/runtime', pythonPath: '/paper/python/bin/python3', backend: 'local'
})};
assert.equal((await PaperLoom.Runtime.resolve()).descriptor, path);
files.delete(path);
assert.equal((await PaperLoom.Runtime.resolve()).descriptor, legacy);
files.delete(legacy);
await assert.rejects(PaperLoom.Runtime.resolve(), /Install\.command/);
""")


def test_local_html_preview_pins_code_python_and_backend_without_changing_stable_preferences():
    run_js(["runtime","service","ui"], """
PaperLoom.config={localHTMLPreview:true,localRuntimeDescriptor:'/preview/runtime.json',minimumExportSchema:11};
Object.assign(prefs,{projectRoot:'/stable',pythonPath:'/stable-python',backend:'local'});
globalThis.PathUtils={join:(...parts)=>parts.join('/'),isAbsolute:path=>path.startsWith('/')};
const data={schema:1,projectRoot:'/preview/runtime',pythonPath:'/tested-python',backend:'wsl',environment:{PAPERBRIDGE_WORKSPACE:'/preview/data'}};
globalThis.IOUtils={exists:async()=>true,readJSON:async path=>{assert.equal(path,'/preview/runtime.json');return data;}};
globalThis.ChromeUtils={importESModule:()=>({Subprocess:{pathSearch:()=>{throw new Error('must use pinned Python');}}})};
const runtime=await PaperLoom.Runtime.resolve();
assert.equal(runtime.projectRoot,data.projectRoot);assert.equal(runtime.pinned,true);
PaperLoom.Service.runtime=runtime;
assert.equal(await PaperLoom.Service.python(runtime.projectRoot),'/tested-python');assert.equal(PaperLoom.Service.backend(),'wsl');
PaperLoom.Tasks={active:null,queue:[]};PaperLoom.Store.refresh=()=>{};
await PaperLoom.UI.applyLocal({projectRoot:'/preview/runtime',pythonPath:'/tested-python',backend:'wsl',autoOCR:true});
assert.equal(prefs.projectRoot,'/stable');assert.equal(prefs.pythonPath,'/stable-python');assert.equal(prefs.backend,'local');assert.equal(prefs.autoOCR,true);
""")


def test_local_html_preview_does_not_reuse_an_old_export_backend():
    run_js(["service"], """
PaperLoom.config={minimumExportSchema:11};
let schema=7;Zotero.HTTP={request:async()=>({response:{protocol:2,export_schema:schema,features:['force-ocr','cancel-ocr','edited-source']}})};
assert.equal(await PaperLoom.Service.online(),false);schema=11;assert.equal(await PaperLoom.Service.online(),true);
""")


def test_another_zotero_session_is_not_mistaken_for_an_external_api():
    run_js(["service"], """
PaperLoom.config={minimumExportSchema:13};
Zotero.HTTP={request:async()=>({response:{protocol:2,export_schema:13,managed_owner:'first',features:['force-ocr','cancel-ocr','edited-source']}})};
assert.equal(await PaperLoom.Service.online(),false);
PaperLoom.Service.instance='second';assert.equal(await PaperLoom.Service.online(),false);
PaperLoom.Service.instance='first';assert.equal(await PaperLoom.Service.online(),true);
""")


def test_local_annotation_comments_are_language_scoped_and_editable_without_pdf_writes():
    run_js(["reader-annotations"], """
const pdf={id:1,key:'pdf',isEditable:()=>true,getAnnotations:()=>[]},record={};
Zotero.Items={get:()=>pdf};Zotero.DataObjectUtilities={generateKey:()=> 'TESTMARK'};
PaperLoom.Store={ensure:()=>record,get:()=>record,flush:async()=>{}};
PaperLoom.ReaderSession={matches:()=>true};
PaperLoom.ReaderUI.readerActor=()=>({sendQuery:async()=>({page:1})});
let comment='我的批注';globalThis.Services={prompt:{prompt:(_win,_title,_text,out)=>{out.value=comment;return true;}}};
const state={reader:{itemID:1},kind:'translate',saved:{hash:'pdf'},frame:{browsingContext:{currentWindowGlobal:{}}}};
const ctrl=PaperLoom.ReaderAnnotations, data={block:'p',target:{quote:'译文'},note:true};
await ctrl.save(state,data);assert.equal(ctrl.list(state)[0].comment,comment);
comment='修改批注';await ctrl.save(state,data);assert.equal(ctrl.list(state).length,1);assert.equal(ctrl.list(state)[0].comment,comment);
state.kind='ocr';assert.equal(ctrl.list(state).length,0);
state.kind='translate';await ctrl.save(state,{...data,note:false,remove:true});assert.equal(ctrl.list(state).length,0);
state.kind='ocr';await ctrl.save(state,{block:'p',localSource:true,source:{quote:'中文原文'},note:true});
assert.equal(ctrl.list(state)[0].scope,'ocr');
assert.equal(pdf.getAnnotations().length,0);
""")


def test_quick_action_targets_focused_paper_without_opening_picker():
    run_js(["tasks"], """
const focused={id:2}, first={id:1};
const win={ZoteroPane:{getSelectedItems:()=>[first,focused],itemsView:{selection:{focused:3},getRow:()=>({ref:focused})}}};
PaperLoom.Tasks.runItems=async(owner,action,items,mode,title)=>{assert.equal(owner,win);
  assert.equal(action,'ocr-translate');assert.deepEqual(items,[focused]);assert.equal(title,true);};
await PaperLoom.Tasks.selected(win,'ocr-translate');
""")


def test_translate_waiting_on_failed_ocr_leaves_other_papers_independent():
    run_js(["tasks"], """
const tasks=PaperLoom.Tasks, a={id:1}, b={id:2}, done=[];
let fail;tasks.ocrCore=()=>new Promise((_resolve,reject)=>fail=reject);
tasks.translateCore=async task=>{done.push(task.source.id);return {};};
const ocr=tasks.enqueue(a,'ocr'), translation=tasks.enqueue(a,'translate');
const results=Promise.allSettled([ocr,translation]);
await tasks.enqueue(b,'translate');fail(new Error('OCR fixture failed'));
assert.deepEqual((await results).map(r=>r.status),['rejected','rejected']);
assert.deepEqual(done,[2]);
""")


def test_batch_deduplicates_and_continues_after_one_failure():
    run_js(["tasks"], """
const sources=[1,2,3].map(id=>({id,getField:()=>`paper ${id}`}));
const task=PaperLoom.Tasks;task.sourceFor=async item=>sources[item-1];
let running=0,max=0;const seen=[];
task.ocrCore=async task=>{running++;max=Math.max(max,running);seen.push(task.source.id);await Promise.resolve();running--;if(task.source.id===2)throw new Error('Broken PDF');return {attachment:{}};};
const window={ZoteroPane:{getSelectedItems:()=>[1,1,2,3]}};
await assert.rejects(task.runItems(window,'ocr',window.ZoteroPane.getSelectedItems()),/Broken PDF/);
assert.deepEqual(seen,[1,2,3]);assert.equal(max,1);
assert.equal(task.lastBatch.done,3);assert.equal(task.lastBatch.success,2);assert.equal(task.lastBatch.failed,1);
assert.equal(task.lastBatch.finished,true);assert.equal(task.pending.size,0);
""")


def test_rapid_edition_uses_its_own_cpu_environment_even_with_old_gpu_preferences():
    run_js(["runtime"], """
PaperLoom.config={ocrMode:'rapidocr',runtimeDirectory:'PaperTranslationMasterRapidOCR'};
PaperLoom.setPref('projectRoot','/old-gpu');PaperLoom.setPref('backend','wsl');
PaperLoom.Runtime.installed=async()=>({projectRoot:'/rapid',pythonPath:'/rapid/python',backend:'local',descriptor:'/rapid/runtime.json'});
const result=await PaperLoom.Runtime.resolve();assert.equal(result.projectRoot,'/rapid');assert.equal(result.backend,'local');
""")


def test_unified_plugin_discovers_cpu_only_install_and_explicit_cpu_among_both():
    run_js(["runtime","service"], """
PaperLoom.config={ocrMode:'official',runtimeDirectory:'PaperTranslationMaster',defaultBackend:'local'};Zotero.isWin=true;
globalThis.Services={env:{get:()=>'/local'}};
globalThis.PathUtils={join:(...parts)=>parts.join('/'),isAbsolute:p=>p.startsWith('/')};
let gpu=false;
globalThis.IOUtils={exists:async p=>!p.includes('/PaperTranslationMaster/')||gpu,
  readJSON:async p=>({schema:1,projectRoot:p.includes('RapidOCR')?'/cpu':'/gpu',pythonPath:p.includes('RapidOCR')?'/cpu/python':'/gpu/python',backend:'local',ocrMode:p.includes('RapidOCR')?'rapidocr':'official'})};
prefs.pythonPath='/old-gpu-python';prefs.backend='wsl';
const cpu=await PaperLoom.Runtime.resolve();assert.equal(cpu.projectRoot,'/cpu');assert.equal(cpu.pythonPath,'/cpu/python');
PaperLoom.Service.runtime=cpu;assert.equal(PaperLoom.Service.ocrMode(),'rapidocr');assert.equal(PaperLoom.Service.backend(),'local');
gpu=true;delete prefs.pythonPath;delete prefs.backend;
const defaultGPU=await PaperLoom.Runtime.resolve();assert.equal(defaultGPU.projectRoot,'/gpu');
prefs.projectRoot='/cpu';prefs.pythonPath='/old-gpu-python';prefs.backend='wsl';
const explicitCPU=await PaperLoom.Runtime.resolve();assert.equal(explicitCPU.projectRoot,'/cpu');assert.equal(explicitCPU.pythonPath,'/cpu/python');
""")


def test_unified_local_wsl_reuses_installed_python_with_a_compatible_runtime():
    run_js(["runtime"], """
PaperLoom.config = {unified: true};
Zotero.isWin = true;
globalThis.Services = {env: {get: () => '/local'}};
globalThis.PathUtils = {join: (...parts) => parts.join('/')};
const runtime = PaperLoom.Runtime;
const gpu = {backend:'wsl', projectRoot:'/legacy/service', pythonPath:'/legacy/python', descriptor:'/legacy/runtime.json'};
const cpu = {backend:'local', projectRoot:'/cpu/service', pythonPath:'/cpu/python', descriptor:'/cpu/runtime.json',
  environment:{PAPERBRIDGE_WORKSPACE:'/cpu/documents'}};
runtime.named = async name => ({PaperTranslationMaster:gpu, PaperTranslationMasterRapidOCR:cpu,
  PaperTranslationMasterUnified:{backend:'local', projectRoot:'/unified/service', pythonPath:'/unified/python'}})[name];
assert.deepEqual(await runtime.localOCR('auto'), {...gpu, projectRoot:'/unified/service',
  workspace:'/local/PaperTranslationMasterUnified/local-wsl', ocrMode:'official', pinned:true});
assert.deepEqual(await runtime.localOCR('cpu'), {...cpu, projectRoot:'/unified/service', workspace:'/cpu/documents',
  ocrMode:'rapidocr', pinned:true});
assert.equal(gpu.projectRoot, '/legacy/service');
""")


def test_single_paper_batch_never_opens_a_reader():
    run_js(["tasks"], """
const source={id:1,getField:()=> 'One paper'};
PaperLoom.Tasks.sourceFor=async item=>item;PaperLoom.Tasks.ocrCore=async()=>({attachment:{}});
PaperLoom.ReaderUI.open=()=>{throw new Error('No automatic reader tabs');};
const batch=await PaperLoom.Tasks.runItems({},'ocr',[source]);
assert.equal(batch.total,1);assert.equal(batch.success,1);assert.equal(batch.finished,true);
""")


def test_picker_lists_papers_without_processing_and_disables_missing_files():
    run_js(["title-translations","tasks","batch-picker"], """
const IOUtils={exists:async path=>path!=='missing'};globalThis.IOUtils=IOUtils;
const paper=(id,title)=>({id,libraryID:1,deleted:false,isRegularItem:()=>true,isAttachment:()=>false,getField:key=>({title,firstCreator:'Author',date:'2025'})[key]||''});
const first=paper(1,'First'),missing=paper(2,'Missing'),noPDF=paper(3,'No PDF');
const pdf=(id,parent,path)=>({id,parentItemID:parent,libraryID:1,attachmentContentType:'application/pdf',isRegularItem:()=>false,isAttachment:()=>true,getFilePathAsync:async()=>path,getField:()=> 'Full text'});
const one=pdf(11,1,'local'),two=pdf(12,2,'missing');
Zotero.Items={get:id=>({1:first,2:missing})[id]};Zotero.Libraries={get:()=>({editable:true,filesEditable:true})};
PaperLoom.Tasks.sourceFor=async item=>{if(item===first||item===one)return one;if(item===missing)return two;throw new Error('No PDF');};
PaperLoom.Tasks.runItems=()=>{throw new Error('Opening selector cannot process anything');};
const owner={ZoteroPane:{getSelectedItems:()=>[first,one],itemsView:{getSortedItems:()=>[first,one,missing,noPDF]}}};
const rows=await PaperLoom.BatchPicker.rows(owner);
assert.equal(rows.length,3);assert.equal(rows[0].available,true);assert.equal(rows[0].preselected,true);
assert.equal(rows[1].available,false);assert.match(rows[1].reason,/缺失/);assert.equal(rows[2].reason,'无 PDF');
assert.equal(rows[2].titleAvailable,true);
""")


def test_picker_submit_uses_checkmarks_instead_of_main_window_selection():
    run_js(["batch-picker"], """
const a={id:1},b={id:2},owner={ZoteroPane:{getSelectedItems:()=>[b]}};
PaperLoom.Tasks={runItems:async(w,action,items)=>{assert.equal(w,owner);assert.equal(action,'translate');assert.deepEqual(items,[a]);return {success:1};}};
const result=await PaperLoom.BatchPicker.submit(owner,'translate',[{id:1,source:a,available:true},{id:2,source:b,available:true}],[1]);
assert.equal(result.success,1);
await assert.rejects(PaperLoom.BatchPicker.submit(owner,'ocr',[],[]),/勾选/);
""")


def test_picker_registration_survives_initial_blank_document_unload():
    run_js(["batch-picker"], """
let unload,opened=0,focused=0;
const dialog={closed:false,addEventListener:(name,callback)=>{if(name==='unload')unload=callback;},focus:()=>focused++,close(){this.closed=true;}};
const owner={openDialog:()=>{opened++;return dialog;}};
PaperLoom.BatchPicker.open(owner,'ocr');
unload({target:{documentURI:'about:blank'}});
assert.equal(PaperLoom.BatchPicker.windows.get(owner),dialog);
PaperLoom.BatchPicker.open(owner,'translate');assert.equal(opened,1);assert.equal(focused,1);
unload({target:{documentURI:'chrome://paperloom/content/batch.xhtml'}});
assert.equal(PaperLoom.BatchPicker.windows.has(owner),false);
""")


def test_appearance_preferences_are_independent_and_reject_css_injection():
    run_js(["appearance"], """
let applied=0;PaperLoom.ReaderUI.states.set('a',{});PaperLoom.ReaderUI.applyOptions=async()=>applied++;
await PaperLoom.Appearance.save({ocrFontFamily:'Times New Roman',translationFontFamily:'Microsoft YaHei',ocrTextColor:'#203040',translationTextColor:'#502010'});
assert.equal(PaperLoom.Appearance.read().translationTextColor,'#502010');assert.equal(prefs.ocrFontFamily,'Times New Roman');assert.equal(applied,1);
assert.throws(()=>PaperLoom.Appearance.validate({ocrFontFamily:'Arial; color:red'}));
assert.throws(()=>PaperLoom.Appearance.validate({ocrTextColor:'url(http://example.com)'}));
await PaperLoom.Appearance.save(PaperLoom.Appearance.defaults);assert.equal(prefs.translationTextColor,'');
""")


def test_editing_open_refreshes_old_controls_but_never_replaces_the_overlay():
    run_js(["editing"], """
const source={id:1,libraryID:1},reader={itemID:1};
Zotero.Items={get:()=>source};Zotero.Libraries={get:()=>({editable:true,filesEditable:true})};
PaperLoom.config={minimumExportSchema:13};PaperLoom.Tasks={forSource:()=>null,queue:[]};
const old={attachmentID:10,attachment:{getFilePathAsync:async()=>'/saved/index.html'}},updated={attachmentID:11};
PaperLoom.Store.saved=async()=>old;
globalThis.PathUtils={parent:()=>'/saved',join:(...args)=>args.join('/')};
let schema=11;
globalThis.IOUtils={exists:async()=>true,readJSON:async()=>({schema})};
let saves=0,opens=0;
PaperLoom.Editing.save=async(r,data,save)=>{assert.equal(r,reader);assert.deepEqual(data,{});assert.equal(save,false);saves++;return updated;};
PaperLoom.ReaderUI.showSaved=async(r,saved,kind)=>{assert.equal(kind,'ocr');assert.equal(saved,schema===11?updated:old);};
PaperLoom.ReaderUI.states.set(reader,{frame:{browsingContext:{currentWindowGlobal:{}}}});
PaperLoom.ReaderUI.readerActor=()=>({sendQuery:async(name,data)=>{assert.equal(name,'editor-command');assert.equal(data.command,'open');opens++;}});
await PaperLoom.Editing.open(reader);assert.equal(saves,1);assert.equal(opens,1);
schema=14;await PaperLoom.Editing.open(reader);assert.equal(saves,1);assert.equal(opens,2);
""")


def test_finished_batch_does_not_label_an_unrelated_task():
    run_js(["ui"], """
const node={};PaperLoom.windows.set({document:{getElementById:()=>node}},[]);
PaperLoom.ReaderUI.refresh=()=>{};
PaperLoom.Tasks={active:{kind:'translate',source:{getField:()=> 'Next paper'},message:'Working'},queue:[],batches:new Map(),lastBatch:{kind:'ocr',total:2,done:2,success:2,finished:true}};
PaperLoom.UI.refreshTasks();assert.ok(node.textContent.startsWith('翻译'));assert.ok(!node.textContent.includes('批量'));
PaperLoom.Tasks.active=null;PaperLoom.UI.refreshTasks();assert.ok(node.textContent.includes('2/2'));
""")
