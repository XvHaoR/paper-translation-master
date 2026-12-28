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
    if (id === 'llm_protocol') value = markup.match(/<html:option value="([^"]+)" selected="selected"/)[1];
    fields[id] = {
      get value() { return value; }, set value(next) { value = String(next); },
      checked: tag.includes('checked="checked"'),
      focus() { this.focused = true; },
      addEventListener(name, callback) { this[name] = callback; },
    };
  }
  const writes = [], tests = [];
  const PL = {
    config: {projectRoot: ''}, pref: (_, fallback) => fallback,
    Service: {online: async () => !!service, ensure: async () => {}},
    Appearance: {read: () => ({})}, UI: {applyLocal: async () => {}},
    request: async (method, url, body) => {
      if (method === 'POST') {
        assert.equal(url, '/api/settings/test');
        tests.push(body);
        return {ok: true};
      }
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
  for (const id of ['llm_context_enabled','llm_protocol','llm_prompt']) assert.equal(fields[id].disabled, false);
  assert.equal(writes.length, 0);
  return {fields, writes, tests};
}

(async () => {
  const fresh = await open(null, null);
  assert.equal(fresh.fields.llm_context_enabled.checked, true);
  assert.equal(fresh.fields.llm_protocol.value, 'auto');
  assert.equal(fresh.fields.llm_prompt.value, '');
  assert.match(markup, /<html:details id="translationAdvanced">[\s\S]*?id="llm_protocol"[\s\S]*?id="llm_prompt"[^>]*maxlength="8000"[\s\S]*?<\/html:details>/);
  assert.match(markup, /<html:option value="chat">/);
  assert.match(markup, /<html:option value="responses">/);
  const previous = {llm_model: 'offline', llm_temperature: 0};
  const upgraded = await open(previous, null);
  assert.equal(upgraded.fields.llm_context_enabled.checked, true);
  assert.equal(upgraded.fields.llm_model.value, 'offline');
  assert.equal(upgraded.fields.llm_protocol.value, 'auto');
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
  // A 0.4.6 service supports the context checkbox, but must not silently
  // ignore a new endpoint choice or custom prompt.
  assert.equal('llm_protocol' in online.writes[0], false);
  online.fields.llm_protocol.value = 'responses';
  await online.fields.testModel.click();
  assert.equal(online.tests.length, 0);
  assert.match(online.fields.status.textContent, /高级翻译/);
  online.fields.llm_protocol.value = 'auto';
  online.fields.llm_prompt.value = 'Use a concise style.';
  await online.fields.saveModel.click();
  assert.equal(online.writes.length, 2);
  assert.match(online.fields.status.textContent, /高级翻译/);
  const current = {...service, llm_protocol: 'chat', llm_prompt: 'English titles', translation_profile: 'basic-v2-318adfff'};
  const advanced = await open(previous, current);
  assert.equal(advanced.fields.llm_protocol.value, 'chat');
  assert.equal(advanced.fields.llm_prompt.value, 'English titles');
  const prompt = '保留模型缩写。\n将 visual grounding 译为视觉定位。';
  advanced.fields.llm_protocol.value = 'responses';
  advanced.fields.llm_prompt.value = '  ' + prompt + '\n';
  await advanced.fields.testModel.click();
  assert.equal(advanced.tests[0].llm_protocol, 'responses');
  assert.equal(advanced.tests[0].llm_prompt, prompt);
  assert.equal(advanced.writes.length, 0);
  assert.equal(current.llm_protocol, 'chat');
  await advanced.fields.saveModel.click();
  assert.equal(advanced.writes[0].llm_protocol, 'responses');
  assert.equal(advanced.writes[0].llm_prompt, prompt);
  const restarted = await open(current, null);
  assert.equal(restarted.fields.llm_protocol.value, 'responses');
  assert.equal(restarted.fields.llm_prompt.value, prompt);
  advanced.fields.llm_prompt.value = '字'.repeat(8001);
  await advanced.fields.saveLocal.click();
  assert.equal(advanced.writes.length, 1);
  assert.equal(advanced.fields.translationAdvanced.open, true);
  assert.equal(advanced.fields.llm_prompt.focused, true);
  advanced.fields.llm_protocol.value = 'auto';
  advanced.fields.llm_prompt.value = ' ';
  await advanced.fields.saveLocal.click();
  assert.equal(advanced.writes[1].llm_prompt, '');
  assert.equal(advanced.writes[1].llm_protocol, 'auto');
  const old = await open(null, previous);
  assert.match(old.fields.status.textContent, /旧.*全文上下文/);
  await old.fields.saveModel.click();
  assert.equal(old.writes.length, 0);
  assert.match(old.fields.status.textContent, /重启/);
  console.log('PASS: settings defaults, protocol, custom prompt, service test, both save actions, offline reload and legacy engine.');
})().catch(error => {console.error(error); process.exitCode = 1;});
