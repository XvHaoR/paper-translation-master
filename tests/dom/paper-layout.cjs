const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {JSDOM}=require('jsdom');
const root=path.resolve(__dirname,'../..');
const cases=new Map();
const test=(name,run)=>cases.set(name,run);
const html=(id,role,text='',page=1)=>`<section class="pl-block" data-block-id="${id}" data-role="${role}" data-block-type="${role.endsWith('_caption')?'caption':role}" data-page="${page}" data-bbox="[0.1,0.2,0.4,0.6]" data-regions='[{"page":${page},"bbox":[0.1,0.2,0.4,0.6]}]'><span class="pl-role">${role}</span><div class="pl-source">${text}</div><div class="pl-target">${text}</div></section>`;
const dom=body=>new JSDOM(`<body><nav></nav><div id="pl-status"></div><main>${body}</main></body>`,{runScripts:'outside-only'});
const ids=node=>Array.from(node.querySelectorAll('.pl-block'),b=>b.dataset.blockId);
const block=(doc,id)=>Array.from(doc.querySelectorAll('.pl-block')).find(b=>b.dataset.blockId===id);
let enhance,exportPage;

test('abstracts',()=>{
  const view=dom(html('h','heading','<h2>Summary</h2>')+[1,2,3,4].map(i=>html('a'+i,'abstract',(i===1?'<h2>Abstract</h2>':'')+`<p>Bullet ${i}</p>`)).join('')+html('intro','heading','<h2>Introduction</h2>')+html('p','paragraph','Main body'));
  const doc=view.window.document;
  const original=Array.from(doc.querySelectorAll('.pl-block'));const attributes=original.map(b=>b.dataset.regions);
  enhance(doc);enhance(doc);
  assert.equal(doc.querySelectorAll('.paper-abstract').length,1);
  assert.deepEqual(ids(doc.querySelector('.paper-abstract')),['h','a1','a2','a3','a4']);
  assert.equal(doc.querySelectorAll('.paper-abstract h2:not([hidden])').length,2); // source and translation Summary
  assert.deepEqual(Array.from(doc.querySelectorAll('.paper-outline a'),a=>a.textContent),['Summary','Introduction']);
  assert.equal(block(doc,'p').closest('.paper-abstract'),null);
  original.forEach((b,i)=>{assert.equal(block(doc,b.dataset.blockId),b);assert.equal(b.dataset.regions,attributes[i]);});
  view.window.close();
});

test('captions',()=>{
  const view=dom(html('image','figure','<img src="image.png">')+html('c1','figure_caption','Fig. 2 | Main caption')+html('c2','figure_caption','lines depict the median value')+html('p','paragraph','Body text')+html('tc1','table_caption','Table 1. Values')+html('tc2','table_caption','Units and explanations')+html('table','table','<table><tr><td>1</td></tr></table>'));
  const doc=view.window.document;enhance(doc);
  assert.deepEqual(ids(doc.querySelector('.paper-figure .paper-media-caption')),['c1','c2']);
  assert.deepEqual(ids(doc.querySelector('.paper-table .paper-media-caption')),['tc1','tc2']);
  assert.equal(block(doc,'p').closest('.paper-media'),null);
  assert.equal(doc.querySelectorAll('.paper-caption-group').length,0);
  assert.equal(block(doc,'c2').querySelectorAll('.pl-source,.pl-target').length,2);
  view.window.close();
});

test('translated tables export target cells once and keep merged columns aligned',()=>{
  const table='<table><tr><th rowspan="2">处理</th><th colspan="2">温度</th></tr><tr><th>均值</th><th>误差</th></tr><tr><td>对照</td><td>12.00</td><td>0.01</td></tr></table>';
  const view=dom(html('t','table',table).replace('处理','Treatment'));
  const doc=view.window.document;
  enhance(doc);
  view.window.eval(fs.readFileSync(path.join(root,'app/static/table_excel.js'),'utf8'));
  const targets=doc.querySelectorAll('.pl-target table');
  assert.equal(targets.length,1);
  assert.equal(doc.querySelector('.pl-source th').textContent,'Treatment');
  const rows=view.window.PaperLoomExcel.tableRows(targets[0]);
  assert.deepEqual(JSON.parse(JSON.stringify(rows)),[['处理','温度',''],['','均值','误差'],['对照','12.00','0.01']]);
  view.window.close();
});

test('boundaries',()=>{
  const view=dom(html('image','figure','<img>')+html('c1','figure_caption','Fig. 2. Caption')+html('c2','figure_caption','Fig. 3. A different numbered figure')+html('body','paragraph','Body barrier')+html('c3','figure_caption','Continuation without an image')+html('tc','table_caption','Table 1. Different type')+html('c4','figure_caption','Next page',2));
  const doc=view.window.document;enhance(doc);
  assert.deepEqual(ids(doc.querySelector('.paper-figure .paper-media-caption')),['c1']);
  for(const id of ['c2','c3','tc','c4'])assert.equal(block(doc,id).closest('.paper-media'),null);
  assert.equal(doc.querySelectorAll('.paper-caption-group').length,4);
  view.window.close();
});

test('orphan-captions',()=>{
  const view=dom(html('a','figure_caption','Figure 1. Caption')+html('b','figure_caption','continuation')+html('h','heading','<h2>Results</h2>')+html('p','paragraph','Body'));
  const doc=view.window.document;enhance(doc);
  assert.deepEqual(ids(doc.querySelector('.paper-caption-group')),['a','b']);
  assert.equal(block(doc,'p').closest('.paper-caption-group'),null);view.window.close();
});

test('footnotes',()=>{
  const view=dom(html('fig','figure','<img>')+html('note1','footnote','Extended Data Fig. 3 | Caption')+html('note2','footnote','Abbreviations'));
  const doc=view.window.document;enhance(doc);
  assert.equal(doc.querySelectorAll('.paper-note').length,2);
  for(const id of ['note1','note2']){block(doc,id).dataset.role='figure_caption';block(doc,id).dataset.blockType='caption';}
  delete doc.body.dataset.paperLayoutVersion;enhance(doc);
  assert.equal(doc.querySelectorAll('.paper-note').length,0);
  assert.deepEqual(ids(doc.querySelector('.paper-figure .paper-media-caption')),['note1','note2']);
  view.window.close();
});

test('mapping-and-export',async()=>{
  const view=dom(html('image','figure','<img src="assets/media/a.png">')+html('a','figure_caption','Fig. 2. Caption')+html('b','figure_caption','Continuation')+html('abstract','abstract','<h2>Abstract</h2><p>Summary</p>'));
  const doc=view.window.document;doc.body.dataset.zoteroBridge='true';
  view.window.eval(fs.readFileSync(path.join(root,'app/static/offline_reader.js'),'utf8'));
  const actions=[];
  doc.addEventListener('PaperLoomAction',event=>{const data=JSON.parse(event.detail);actions.push(data);doc.dispatchEvent(new view.window.CustomEvent('PaperLoomActionResult',{detail:JSON.stringify({id:data.id,value:true})}));});
  const continuation=block(doc,'b'),regions=continuation.dataset.regions;
  enhance(doc);continuation.querySelector('[data-action="locate"]').click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(actions.length,1);assert.equal(actions[0].block,'b');assert.equal(actions[0].revealPDF,true);
  assert.equal(JSON.stringify(actions[0].regions),regions);assert.equal(block(doc,'b'),continuation);
  assert.equal(doc.querySelectorAll('[data-block-id="b"]').length,1);
  const exported=exportPage(doc,'paper-assets');
  assert.ok(!exported.includes('data-action="locate"'));assert.ok(exported.includes('paper-assets/media/a.png'));
  const saved=new JSDOM(exported);enhance(saved.window.document);
  assert.equal(saved.window.document.querySelectorAll('.paper-media').length,1);
  assert.deepEqual(ids(saved.window.document.querySelector('.paper-media-caption')),['a','b']);
  assert.equal(saved.window.document.querySelectorAll('.paper-abstract').length,1);
  assert.equal(block(saved.window.document,'b').dataset.regions,regions);
  saved.window.close();view.window.close();
});

test('legacy recovered programs survive standalone export',async()=>{
  const {restorePrograms}=await import(pathToFileURL(path.join(root,'zotero/content/reader-programs.mjs')));
  const view=dom(html('before','paragraph','Text')+html('after','paragraph','End'));
  const doc=view.window.document;
  const text='Algorithm 1\n  if a < b then\n    f <script>alert(1)</script>\n  return $x$';
  const row={id:"algo",type:"unknown",layout_label:"algorithm",page:2,bbox:[0,.1,.5,.8],content:{text}};
  const data=doc.createElement('script');data.id='pl-editor-data';data.type='application/json';
  data.textContent=JSON.stringify({blocks:[{id:'before'},row,{...row,id:'hidden'},{...row,id:'edited'},{id:'after'}],
    changes:{hidden:{deleted:true},edited:{markdown:''}}});
  doc.body.append(data);
  enhance(doc);
  const sent=[];
  restorePrograms(doc,null,async e=>sent.push(e));
  restorePrograms(doc,null,async e=>sent.push(e));
  assert.deepEqual(ids(doc),['before','algo','after']);
  const algo=doc.getElementById('pl-anchor-algo');
  assert.equal(algo.querySelector('script'),null);
  assert.equal(algo.querySelector('.pl-program-body').textContent,text);
  algo.querySelector('button[data-action="copy-code"]').click();
  assert.deepEqual(sent,[{type:'copy-code',text}]);
  const saved=new JSDOM(exportPage(doc,'paper-files'));
  const standalone=saved.window.document;
  enhance(standalone);
  let copied;
  standalone.execCommand=name=>{assert.equal(name,'copy');copied=standalone.querySelector('textarea').value;return true;};
  standalone.querySelector('button[data-action="copy-code"]').click();
  assert.equal(copied,text);
  assert.equal(standalone.querySelector('textarea'),null);
  assert.equal(sent.length,1);
  saved.window.close();view.window.close();
});

test('algorithm evidence enlarges without locating the PDF or loading remote images',()=>{
  const view=dom(html('a','algorithm','<details class="pl-program-original"><summary>核对原图</summary><a data-paper-zoom="true" href="assets/crops/a.png"><img src="assets/crops/a.png"></a></details>'));
  const doc=view.window.document;enhance(doc);
  const dialogue=doc.querySelector("dialog.paper-image-dialog");
  dialogue.showModal=()=>{dialogue.open=true;};
  const image=doc.querySelector(".pl-program-original img");
  assert.equal(image.dispatchEvent(new view.window.MouseEvent("click",{bubbles:true,cancelable:true})),false);
  assert.ok(dialogue.open);
  assert.equal(dialogue.querySelector("img").getAttribute("src"),"assets/crops/a.png");
  const saved=new JSDOM(exportPage(doc,'paper-files'));
  const standalone=saved.window.document;
  assert.equal(standalone.querySelector("dialog img").getAttribute("src"),null);
  assert.equal(standalone.querySelector(".pl-program-original a").getAttribute("href"),"paper-files/crops/a.png");
  saved.window.close();view.window.close();
});

test('editor-types',async()=>{
  const view=dom(html('p','paragraph','First abstract paragraph')+html('note','footnote','Extended Data Fig. 3. Caption')+html('abstract','abstract','<h2>Abstract</h2><p>Last abstract paragraph</p>'));
  const doc=view.window.document;
  const payload={blocks:[['p','paragraph','First abstract paragraph'],['note','footnote','Extended Data Fig. 3. Caption'],['abstract','abstract','Last abstract paragraph']].map(([id,type,text])=>({id,type,content:{text}})),changes:{},insertions:[]};
  const data=doc.createElement('script');data.id='pl-editor-data';data.type='application/json';data.textContent=JSON.stringify(payload);doc.body.append(data);
  view.window.structuredClone=structuredClone;
  view.window.HTMLElement.prototype.scrollIntoView=()=>{}; // jsdom has no viewport
  view.window.eval(fs.readFileSync(path.join(root,'app/static/offline_reader.js'),'utf8'));
  view.window.eval(fs.readFileSync(path.join(root,'app/static/ocr_editor.js'),'utf8'));
  enhance(doc);
  assert.equal(doc.querySelectorAll('[data-action="editor-type"]').length,3);
  for(const [id,role] of [['p','abstract'],['note','figure_caption']]){
    block(doc,id).querySelector('[data-action="editor-type"]').click();
    const select=block(doc,id).querySelector('select[aria-label="内容类型"]');
    assert.equal(doc.activeElement,select);select.value=role;
    select.dispatchEvent(new view.window.Event('change',{bubbles:true}));
  }
  assert.equal(view.window.PaperLoomEditor.draft.changes.p.role,'abstract');
  assert.equal(view.window.PaperLoomEditor.draft.changes.note.role,'figure_caption');
  assert.ok(!('markdown' in view.window.PaperLoomEditor.draft.changes.p));
  assert.ok(!('markdown' in view.window.PaperLoomEditor.draft.changes.note));
  const transfer={setData(){}};
  const drag=new view.window.Event('dragstart',{bubbles:true});
  Object.defineProperty(drag,'dataTransfer',{value:transfer});
  block(doc,'note').querySelector('[data-action="editor-move"]').dispatchEvent(drag);
  const drop=new view.window.Event('drop',{bubbles:true,cancelable:true});
  Object.defineProperties(drop,{clientY:{value:-1},dataTransfer:{value:transfer}});
  block(doc,'p').dispatchEvent(drop);
  assert.deepEqual([...doc.querySelectorAll('.pl-edit-stage .pl-block')].map(n=>n.dataset.blockId),['note','p','abstract']);
  let saved;view.window.PaperLoomOffline.action=async data=>{saved=data;};
  doc.querySelector('[data-action="editor-save"]').click();await new Promise(resolve=>setImmediate(resolve));
  assert.equal(saved.type,'save-ocr-edits');assert.equal(saved.changes.note.role,'figure_caption');
  assert.deepEqual(Array.from(saved.moved),['note']);assert.deepEqual(Array.from(saved.order),['note','p','abstract']);
  doc.querySelector('[data-action="editor-cancel"]').click();assert.equal(doc.body.classList.contains('pl-editing'),false);
  assert.equal(Object.keys(view.window.PaperLoomEditor.draft.changes).length,0);
  view.window.close();
});

test('reader-toolbar-rerender', () => {
  const view = dom('');
  const {window} = view;
  const doc = window.document;
  const reader = {itemID: 1, _window: window, _iframeWindow: window};
  window.Zotero = {Items: {get: () => ({attachmentContentType: 'application/pdf'})}};
  window.PaperLoom = {alive: true, pref: () => '0.5', run: (_window, callback) => callback};
  window.eval(fs.readFileSync(path.join(root, 'zotero/modules/localization.js'), 'utf8'));
  window.eval(fs.readFileSync(path.join(root, 'zotero/modules/reader.js'), 'utf8'));
  const ui = window.PaperLoom.ReaderUI;
  const activated = [];
  ui.setMode = (activeReader, mode) => { assert.equal(activeReader, reader); activated.push(mode); };
  const toolbar = doc.querySelector('nav');
  const render = () => ui.toolbar({reader, doc, append: node => toolbar.append(node)});
  render();
  for (const mode of ['split', 'ocr', 'original']) {
    const selector = `button[data-mode="${mode}"]`;
    const pressed = toolbar.querySelector(selector);
    const pointer = new window.Event('pointerdown', {bubbles: true, cancelable: true});
    pressed.dispatchEvent(pointer);
    assert.equal(pointer.defaultPrevented, true);
    toolbar.replaceChildren();
    render();
    assert.equal(toolbar.querySelector(selector), pressed);
    pressed.click();
  }
  assert.deepEqual(activated, ['split', 'ocr', 'original']);
  view.window.close();
});

test('traditional-ui', async () => {
  const script = fs.readFileSync(path.join(root, 'zotero/modules/localization.js'), 'utf8');
  const strings = fs.readFileSync(path.join(root, 'zotero/content/zh-TW.json'), 'utf8');
  for (const file of ['settings', 'batch', 'semantic']) {
    const window = new JSDOM(fs.readFileSync(path.join(root, 'zotero/content', file + '.xhtml'), 'utf8'),
      {contentType: 'application/xhtml+xml', runScripts: 'outside-only'}).window;
    const doc = window.document;
    window.PaperLoom = {rootURI: 'file:///'};
    window.Zotero = {File: {getResourceAsync: async url => url.endsWith('zh-TW.json') ? strings : fs.readFileSync(path.join(root, 'zotero/content/en.json'), 'utf8')}};
    window.eval(script);
    const addon = window.PaperLoom;
    const label = doc.getElementById(file === 'semantic' ? 'search' : 'close');
    const original = label.textContent;
    await addon.loadLocale('zh-CN');
    addon.localizeDialog(doc);
    assert.equal(label.textContent, original);
    await addon.loadLocale('zh-Hant-TW');
    addon.localizeDialog(doc);
    assert.equal(label.textContent, original === '关闭' ? '關閉' : '語意搜尋');
    assert.equal(doc.documentElement.getAttribute('lang'), 'zh-TW');
    const paperTitle = '简体标题 {1}';
    assert.equal(addon.t`PDF 第 ${7} 页`, 'PDF 第 7 頁');
    assert.equal(addon.t`未收錄的介面訊息：${paperTitle}`, '未收錄的介面訊息：简体标题 {1}');
    await addon.loadLocale('en-US');
    assert.equal(addon.t('关闭'), 'Close');
    window.close();
  }
});

const fileBase = pathToFileURL(path.join(root, "zotero")).href + "/";
test('multilingual-ui', async () => {
  const script = fs.readFileSync(path.join(root, "zotero/modules/localization.js"), "utf8");
  const samples = [
    ["en-US", "en", "Close", "Approve and save"],
    ["ja-JP", "ja", "閉じる", "承認して保存"],
    ["es-MX", "es", "Cerrar", "Aprobar y guardar"],
    ["fr-CA", "fr", "Fermer", "Approuver et enregistrer"],
    ["de-DE", "de", "Schließen", "Genehmigen und speichern"],
    ["ko-KR", "en", "Close", "Approve and save"],
  ];
  for (const [requested, locale, close, approve] of samples) {
    const docPath = path.join(root, "zotero/content/settings.xhtml");
    const window = new JSDOM(fs.readFileSync(docPath, "utf8"),
      {contentType: "application/xhtml+xml", runScripts: "outside-only"}).window;
    window.PaperLoom = {rootURI: fileBase};
    window.Zotero = {File: {getResourceAsync: readCatalog}};
    window.eval(script);
    const addon = window.PaperLoom;
    await addon.loadLocale(requested, "auto");
    addon.localizeDialog(window.document);
    assert.equal(window.document.documentElement.getAttribute("lang"), locale);
    assert.equal(window.document.getElementById("close").textContent, close);
    assert.equal(window.document.getElementById("mcpApprove").textContent, approve);
    await addon.loadLocale(requested, "zh-TW");
    assert.equal(addon.t("关闭"), "關閉");
    window.close();
  }
  const english = JSON.parse(await readCatalog(fileBase + "content/en.json"));
  const tokens = value => (value.match(/\{\d+\}/g) || []).sort();
  for (const lang of ["ja", "es", "fr", "de"]) {
    const catalog = JSON.parse(await readCatalog(fileBase + "content/" + lang + ".json"));
    assert.deepEqual(Object.keys(catalog).sort(), Object.keys(english).sort());
    for (const [key, text] of Object.entries(catalog)) assert.deepEqual(tokens(text), tokens(key), key);
  }
  function readCatalog(url) { return fs.readFileSync(new URL(url), "utf8"); }
});

test('saved-reader-ui-language', async () => {
  const {localizeReader} = await import(pathToFileURL(path.join(root, "zotero/content/reader-localization.mjs")));
  const {window} = dom('<section class="pl-block"><div class="pl-block-tools"><button data-action="locate">第 3 页 · 对照 PDF</button></div><p>正文</p><div class="pl-edit-fields"><label>内容类型 <select><option>正文</option></select></label><textarea aria-label="Markdown 内容"></textarea></div></section>');
  const {document} = window;
  const strings = JSON.parse(fs.readFileSync(path.join(root, "zotero/content/de.json"), "utf8"));
  const observer = localizeReader(document, strings);
  assert.equal(document.querySelector("[data-action=locate]").textContent, "Seite 3 · im PDF anzeigen");
  assert.equal(document.querySelector("option").textContent, "Fließtext");
  assert.equal(document.querySelector("textarea").getAttribute("aria-label"), "Markdown-Inhalt");
  assert.equal(document.querySelector("p").textContent, "正文");
  document.querySelector(".pl-block-tools").insertAdjacentHTML("beforeend", '<button>复制 LaTeX</button>');
  await new Promise(resolve => window.queueMicrotask(resolve));
  assert.equal(document.querySelector(".pl-block-tools button:last-child").textContent, "LaTeX kopieren");
  observer.disconnect();
  window.close();
});


(async()=>{
  ({enhance,exportPage}=await import(pathToFileURL(path.join(root,'zotero/content/paper-layout.mjs'))));
  const name=process.argv[2];
  if(name==='--file'){
    const view=new JSDOM(fs.readFileSync(process.argv[3],'utf8'));enhance(view.window.document);
    const doc=view.window.document;
    for(const [wrapper,expected] of JSON.parse(process.argv[4]||'[]'))assert.deepEqual(ids(doc.querySelector(wrapper)),expected);
    console.log(JSON.stringify({blocks:doc.querySelectorAll('.pl-block').length,abstracts:doc.querySelectorAll('.paper-abstract').length,figures:doc.querySelectorAll('.paper-figure').length,captions:doc.querySelectorAll('.paper-media-caption:not(:empty)').length}));
    view.window.close();return;
  }
  assert.ok(!name||cases.has(name),'Unknown DOM test');
  for(const [label,run] of cases)if(!name||name===label){await run();console.log('PASS '+label);}
})().catch(error=>{console.error(error);process.exitCode=1;});
