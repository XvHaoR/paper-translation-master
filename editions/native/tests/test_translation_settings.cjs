// Exercise the settings dialog with in-memory elements and a local service stub.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname, '../addon', name), 'utf8');
const markup = read('content/settings.xhtml');
const runtime = read('modules/runtime.js');
const dialog = read('content/settings.js');

async function open(disk, service) {
  let ready;
  const fields = {};
  for (const [tag, id] of markup.matchAll(/<html:[^>]*?\bid="([^"]+)"[^>]*>/g)) {
    let value = tag.match(/value="([^"]+)"/)?.[1] || '';
    fields[id] = {
      get value() { return value; }, set value(next) { value = String(next); },
      checked: tag.includes('checked="checked"'),
      addEventListener(name, callback) { this[name] = callback; },
    };
  }
  const writes = [];
  const PL = {
    config: {projectRoot: ''}, pref: (_, fallback) => fallback,
    Service: {online: async () => !!service, ensure: async () => {}},
    Appearance: {read: () => ({})}, UI: {applyLocal: async () => {}},
    request: async (method, url, body) => {
      assert.equal(url, '/api/settings');
      if (method === 'GET') return service;
      assert.equal(method, 'PUT');
      writes.push(body);
      return Object.assign(service, body);
    },
  };
  vm.runInNewContext(runtime, {PaperLoom: PL});
  PL.Runtime.resolve = async () => null;
  PL.Runtime.translationSettings = async () => disk;
  const window = {
    arguments: [{wrappedJSObject: {controller: PL}}],
    document: {getElementById(id) {assert.ok(fields[id], id); return fields[id];}},
    addEventListener(name, callback) {if (name === 'DOMContentLoaded') ready = callback;},
  };
  vm.runInNewContext(dialog, {window});
  await ready();
  assert.equal(fields.llm_context_enabled.disabled, false);
  assert.equal(writes.length, 0);
  return {fields, writes};
}

(async () => {
  const fresh = await open(null, null);
  assert.equal(fresh.fields.llm_context_enabled.checked, true);
  const previous = {llm_model: 'offline', llm_temperature: 0};
  const upgraded = await open(previous, null);
  assert.equal(upgraded.fields.llm_context_enabled.checked, true);
  assert.equal(upgraded.fields.llm_model.value, 'offline');
  const service = {...previous, llm_context_enabled: false};
  const online = await open(previous, service);
  assert.equal(online.fields.llm_context_enabled.checked, false);
  online.fields.llm_context_enabled.checked = true;
  await online.fields.saveModel.click();
  assert.equal(online.writes.length, 1, online.fields.status.textContent);
  assert.equal(online.writes[0].llm_context_enabled, true);
  assert.equal(online.writes[0].llm_temperature, 0);
  assert.equal('llm_api_key' in online.writes[0], false);
  online.fields.llm_context_enabled.checked = false;
  await online.fields.saveLocal.click();
  assert.equal(online.writes[1].llm_context_enabled, false);
  assert.equal((await open(service, null)).fields.llm_context_enabled.checked, false);
  const old = await open(null, previous);
  assert.match(old.fields.status.textContent, /旧.*全文上下文/);
  await old.fields.saveModel.click();
  assert.equal(old.writes.length, 0);
  assert.match(old.fields.status.textContent, /重启/);
  console.log('PASS: settings defaults, upgrade, both save actions, offline reload and legacy engine.');
})().catch(error => {console.error(error); process.exitCode = 1;});
