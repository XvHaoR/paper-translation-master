// Run with `node tests/test_tasks.cjs`; no Zotero, files or network are modified.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const current = JSON.parse(fs.readFileSync(path.join(__dirname, '../addon/config.json'), 'utf8')).nativeParserVersion;
const old = 'native-layout-v8-page-structure';
const code = fs.readFileSync(path.join(__dirname, '../addon/modules/tasks.js'), 'utf8');
const runtime = fs.readFileSync(path.join(__dirname, '../addon/modules/runtime.js'), 'utf8');

async function check({ocrVersion, translationVersion, edited = false, stale = false, snapshot = null,
  profile = 'context-v1', currentProfile, enabled = true, refresh}) {
  const attachment = {getFilePathAsync: async () => '/saved/index.html'};
  const ocr = {attachment, nativeParserVersion: ocrVersion, editRevision: edited ? 'user-edit' : null};
  const translation = {attachment, nativeParserVersion: translationVersion, translationProfile: profile};
  const PL = {
    alive: true, config: {nativeParserVersion: current},
    Editing: {stale: () => stale}, Service: {ensure: async () => {}},
    request: async (method, route) => {
      assert.equal(method, 'GET');
      assert.equal(route, '/api/settings');
      return enabled === null ? {} : {llm_context_enabled: enabled, translation_profile: currentProfile};
    },
    Store: {saved: async (_, kind) => kind === 'ocr' ? ocr : translation, get: () => ({}), set: () => {}},
  };
  vm.runInNewContext(runtime, {PaperLoom: PL});
  vm.runInNewContext(code, {PaperLoom: PL, PathUtils: {join: path.join, parent: path.dirname},
    IOUtils: {exists: async () => !!snapshot, readJSON: async () => ({document: {parser: snapshot}})}});
  PL.Tasks.fingerprint = async () => ({hash: 'pdf-hash'});
  PL.Tasks.ocrCore = async () => {throw new Error('REFRESH_SOURCE');};
  const run = () => PL.Tasks.translateCore({source: {}, language: 'zh'});
  if (enabled === null) await assert.rejects(run, /旧.*全文上下文/);
  else if (currentProfile === '') await assert.rejects(run, /配置标识/);
  else if (refresh) await assert.rejects(run, /REFRESH_SOURCE/);
  else assert.equal(await run(), translation);
}

async function checkEditedAndOffline() {
  const source = {id: 1, libraryID: 1};
  const ocr = {documentID: 'doc', nativeParserVersion: old, editRevision: 'user-edit'};
  const previous = {attachmentID: 2, translationProfile: 'basic-v1'};
  const calls = [];
  const PL = {
    alive: true, config: {nativeParserVersion: current}, language: () => 'zh',
    UI: {refreshTasks: () => {}},
    ReaderUI: {open: async () => ({}), setMode: async () => {}, showSaved: async (_, saved) => assert.equal(saved, previous)},
    Service: {ensure: async () => calls.push('service')},
    Editing: {stale: () => false, uploadSource: async (_, value) => {assert.equal(value, ocr); calls.push('upload-edit');}},
    Store: {saved: async (_, kind) => kind === 'ocr' ? ocr : previous, get: () => ({}), set: () => {}, flush: async () => {}},
    request: async (method, route, body) => {
      calls.push(method + ' ' + route);
      if (route === '/api/settings') return {llm_context_enabled: true, translation_profile: 'context-v2-0081dd0c',
        llm_model: 'local', llm_base_url: 'local'};
      assert.equal(body.source_revision, 'user-edit');
      return {translation_profile: 'context-v2-0081dd0c'};
    },
    Artifacts: {download: async (_, kind, hash, artifact) => artifact},
  };
  vm.runInNewContext(runtime, {PaperLoom: PL});
  vm.runInNewContext(code, {PaperLoom: PL, Zotero: {Libraries: {get: () => ({editable: true, filesEditable: true})}}});
  PL.Tasks.sourceFor = async () => source;
  PL.Tasks.fingerprint = async () => ({hash: 'pdf-hash'});
  PL.Tasks.parse = async () => assert.fail('edited text must not be reparsed');
  await PL.Tasks.runItems({}, 'open-translation', [source]);
  assert.deepEqual(calls, []);
  const result = await PL.Tasks.translateCore({source, language: 'zh'});
  assert.equal(result.translation_profile, 'context-v2-0081dd0c');
  assert.deepEqual(calls, ['service', 'GET /api/settings', 'upload-edit', 'POST /api/documents/doc/translations']);
}

(async () => {
  await check({ocrVersion: old, refresh: true});
  await check({ocrVersion: current, refresh: true});
  await check({ocrVersion: current, translationVersion: old, refresh: true});
  await check({ocrVersion: current, translationVersion: current, refresh: false});
  await check({ocrVersion: old, edited: true, refresh: false});
  await check({snapshot: {name: 'pymupdf-layout', auto_parser_version: old}, refresh: true});
  await check({snapshot: {name: 'legacy-ocr'}, refresh: false});
  await check({profile: null, refresh: true});
  await check({profile: 'basic-v1', refresh: true});
  await check({profile: 'context-v1', enabled: false, refresh: true});
  await check({profile: 'basic-v1', enabled: false, refresh: false});
  await check({profile: 'context-v1', stale: true, refresh: true});
  await check({profile: 'context-v1', enabled: null});
  // The mode can stay the same while the model, provider, temperature,
  // instructions or protocol changes. Compare the entire service profile.
  const currentProfile = 'context-v2-faf1cd88';
  await check({profile: currentProfile, currentProfile, refresh: false});
  await check({profile: currentProfile, currentProfile: 'context-v2-183ada13', refresh: true});
  await check({profile: 'context-v1', currentProfile, refresh: true});
  await check({profile: currentProfile, currentProfile, stale: true, refresh: true});
  await check({profile: 'basic-v2-e0127ed2', currentProfile: 'basic-v2-e0127ed2', enabled: false, refresh: false});
  await check({profile: 'context-v1', currentProfile: ''});
  await checkEditedAndOffline();
  console.log('PASS: 20 cache, profile, offline access and manual-edit cases.');
})().catch(error => {console.error(error); process.exitCode = 1;});
