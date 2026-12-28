// Presentation-only recovery for snapshots saved before algorithms were a
// reader type. Do not write the attachment, re-run OCR, or renumber anchors.
const title = /^\s*(?:algorithm(?:e)?|algoritmo|pseudo[- ]?code|算法|演算法|伪代码|偽代碼|アルゴリズム)\s*[A-Z]?\d+/i;
const known = /^(?:algorithm|algorithm_body|pseudo_?code|code|code_block)$/i;

function sourceRows(doc, supplied) {
  const encoded = doc.querySelector("#pl-editor-data")?.textContent;
  if (!encoded) return Array.isArray(supplied) && supplied.length <= 20000 ? supplied : [];
  if (encoded.length > 20 * 1024 * 1024) return [];
  let payload;
  try { payload = JSON.parse(encoded); }
  catch { return []; }
  const {blocks, changes = {}, order} = payload || {};
  if (!Array.isArray(blocks) || blocks.length > 20000) return [];
  const active = blocks.filter(b => {
    const change = changes?.[b?.id];
    return b?.id && !change?.deleted && !change?.role && change?.markdown == null;
  });
  if (!Array.isArray(order) || !order.length || order.length > 20000) return active;
  const byId = new Map(active.map(b => [b.id, b]));
  return order.map(id => byId.get(id)).filter(Boolean);
}

function followsTitle(row, previous) {
  if (!previous || row.page !== previous.page || !title.test(previous.content?.text || "")
      || !Array.isArray(previous.bbox) || !Array.isArray(row.bbox)) return false;
  const [x,y,,end] = previous.bbox || [], [left,top] = row.bbox || [];
  return Math.abs(x-left) <= .09 && y <= top && top-end >= -.025 && top-end <= .035 &&
    (row.content.text.match(/^\s*(?:(?:input|require|output|输入|輸入)\s*[:：]|(?:if|return|end|while|for)\b)/gim) || []).length >= 2;
}

export function restorePrograms(doc, supplied, action) {
  const main = doc.querySelector("main");
  if (!main || Number(doc.body.dataset.exportSchema) >= 15 || main.dataset.programsRestored) return;
  const rows = sourceRows(doc, supplied);
  if (!rows.length) return;
  const existing = new Map(Array.from(main.querySelectorAll(".pl-block[data-block-id]"), b => [b.dataset.blockId, b]));
  const node = (tag, cls, text) => {
    const el = doc.createElement(tag);
    el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  };
  const anchor = block => {
    if (!block) return null;
    while (block.parentElement && block.parentElement !== main) block = block.parentElement;
    return block.parentElement === main ? block : null;
  };
  const send = async data => {
    try { await action(data); return true; }
    catch (error) {
      const status = doc.querySelector("#pl-status");
      if (status) status.textContent = error.message;
      return false;
    }
  };
  let budget = 512000, cursor = null;
  for (let i=0; i<rows.length; i++) {
    const row = rows[i], text = row?.content?.text;
    const found = existing.get(row?.id);
    if (found) cursor = anchor(found);
    if (typeof row?.id !== "string" || !row.id || typeof text !== "string" || !text.trim() || text.length > Math.min(budget,100000)) continue;
    const explicit = ["algorithm","code"].includes(row.type) || (row.type === "unknown" && known.test(row.layout_label));
    const split = !explicit && found && row.placement !== "manual" && followsTitle(row,rows[i-1]);
    if (!split && (!explicit || found)) continue;
    if (!Number.isInteger(row.page) || row.page < 1) continue;
    const bbox = Array.isArray(row.bbox) && row.bbox.length === 4 &&
      row.bbox.every(n => Number.isFinite(n) && n>=0 && n<=1) ? row.bbox : [];
    budget -= text.length;
    const isCode = explicit && (row.type === "code" || /^code/.test(row.layout_label));
    const label = isCode ? "代码" : "伪代码", copyText = isCode ? "复制代码" : "复制伪代码";
    const program = node("div","pl-program");
    program.dir = "ltr";
    const heading = split ? String(rows[i-1].content.text || "").trim().slice(0, 500) : "";
    const code = heading && heading.length + text.length < 100000 ? heading + "\n" + text : text;
    program.dataset.codeSource = code;
    const head = node("div","pl-program-head"), copy = node("button","",copyText);
    copy.type = "button"; copy.dataset.action = "copy-code";
    copy.addEventListener("click",async event => {
      event.stopPropagation();
      if (await send({type:"copy-code",text:code})) {
        copy.textContent = "已复制";
        doc.defaultView.setTimeout(() => { copy.textContent = copyText; },1200);
      }
    });
    head.append(node("strong","",label),copy);
    program.append(head);
    if (split) {
      // Preserve existing translation, selections and annotation offsets.
      found.classList.add("pl-program-legacy");
      found.querySelector(".pl-block-tools")?.after(program);
      if (!program.parentNode) found.prepend(program);
      continue;
    }
    const block = node("section","pl-block");
    block.id = "pl-anchor-" + row.id;
    const kind = isCode ? "code" : "algorithm";
    Object.assign(block.dataset,{blockId:row.id, page:String(row.page), bbox:JSON.stringify(bbox),
      regions:"[]",role:kind,paperRole:kind,blockType:kind});
    const tools = node("div","pl-block-tools");
    const locate = node("button","", "第 " + row.page + " 页 · 对照 PDF");
    locate.type = "button"; locate.dataset.action = "locate";
    const jump = revealPDF => send({type:"locate",block:row.id,page:row.page,bbox,revealPDF,regions:[]});
    locate.addEventListener("click",event => { event.stopPropagation(); jump(true); });
    tools.append(locate);
    const target = node("div","pl-target");
    program.append(node("div","pl-program-body",text));
    target.append(program);
    block.append(tools,target);
    block.addEventListener("click",event => {
      if (!event.target.closest("button") && doc.defaultView.getSelection().isCollapsed) jump(false);
    });
    if (cursor) cursor.after(block);
    else main.prepend(block);
    existing.set(row.id,block);
    cursor = block;
  }
  main.dataset.programsRestored = "true";
}
