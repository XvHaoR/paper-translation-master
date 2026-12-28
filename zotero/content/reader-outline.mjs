// Extract an outline on demand from the actual, possibly edited, reader.
// Keep snapshot HTML in the content process. Only small plain labels cross.
function preview(el, around = "") {
  if (!el) return "";
  const copy = el.cloneNode(true);
  for (const node of copy.querySelectorAll("button,summary,.pl-program-head,.pl-block-tools,.pl-role,script,style,annotation")) node.remove();
  for (const formula of copy.querySelectorAll("[data-latex]")) formula.textContent = formula.dataset.latex;
  const text = copy.textContent.trim().replace(/\s+/g," ");
  const index = around ? text.indexOf(around) : -1;
  if (around && index < 0) return "";
  if (index < 0) return text.slice(0,180);
  const start = Math.max(0,index - 55), end = index + around.length + 35;
  return (start ? "…" : "") + text.slice(start,end) + (end < text.length ? "…" : "");
}

function definitions(node) {
  const encoded = node.dataset.paperTerms;
  if (!encoded || encoded.length > 40000) return [];
  try {
    const terms = JSON.parse(encoded);
    if (!Array.isArray(terms)) return [];
    const translated = node.querySelector(".pl-source") && node.querySelector(".pl-target");
    return terms.slice(0,200).filter(t => Array.isArray(t) && typeof t[0] === "string" &&
      /^[A-Z]{2,9}$/.test(t[0]) && typeof t[1] === "string" && t[1].length <= 120)
      .map(([key, phrase]) => ({kind:"term",review:false,text:key+" · "+phrase,
                               source:preview(translated,key)}));
  }
  catch (_) { return []; }
}

export function documentOutline(doc) {
  const rows = [];
  const main = doc.querySelector("main") || doc.body;
  let abstract = false;
  for (const node of main.querySelectorAll(".pl-block[data-block-id]")) {
    if (rows.length >= 5000) break;
    if (node.closest(".pl-deleted,[hidden],.pl-edit-stage")) continue;
    const d = node.dataset, type = d.blockType, page = Number(d.page) || 0;
    for (const entry of definitions(node)) {
      if (rows.length >= 5000) return rows;
      rows.push({id:d.blockId,page,...entry});
    }
    const check = node.querySelector(".paper-warning");
    let kind = null, target = node, text = "", source = "";
    if (["document_title","heading"].includes(type) || type === "abstract" && !abstract) kind = "section";
    else if (["figure","table"].includes(type)) {
      kind = type;
      const label = node.closest(".paper-media")?.querySelector("figcaption .pl-block");
      if (label) target = label;
      else if (kind === "table") text = preview(node.querySelector("tr"));
      else text = node.querySelector("img")?.alt || "";
    }
    else if (node.querySelector(".pl-step-title")) kind = "algorithm";
    else if (["algorithm","code"].includes(type) || node.querySelector(".pl-program")) {
      kind = "algorithm";
      text = (node.querySelector(".pl-program")?.dataset.codeSource || "").split("\n",1)[0];
    }
    else if (type === "equation_block") {
      kind = "equation";
      const number = node.querySelector(".paper-equation-number")?.textContent;
      text = [number,node.querySelector("[data-latex]")?.dataset.latex].filter(Boolean).join("  ");
    }
    abstract = type === "abstract";
    if (!kind && !check) continue;
    if (text) text = text.slice(0,180);
    else {
      text = preview(target.querySelector(".pl-target"));
      source = preview(target.querySelector(".pl-source"));
      if (source === text) source = "";
    }
    const note = check ? Array.from(node.querySelectorAll(".paper-warning"), el => preview(el))
      .filter(Boolean).join(" · ").slice(0,220) : "";
    rows.push({id:d.blockId,kind:kind||"check",page,text,source,note,review:!!check});
    if (rows.length >= 5000) break;
  }
  return rows;
}

export function jumpOutline(actor, data) {
  const doc = actor.document, win = doc.defaultView;
  const back = actor.outlineBack;
  if (data.back) {
    if (back?.doc !== doc) return null;
    actor.interactions?.suppressScroll();
    doc.querySelectorAll(".pl-block.selected").forEach(b => b.classList.remove("selected"));
    for (const b of back.selected) if (b.isConnected) b.classList.add("selected");
    doc.body.classList.toggle("has-selection",back.focus);
    win.scrollTo({left:back.x,top:back.y,behavior:"instant"});
    actor.outlineBack = null;
    return true;
  }
  const node = Array.from(doc.querySelectorAll(".pl-block[data-block-id]")).find(b => b.dataset.blockId === data.id);
  if (!node) return null;
  const selected = Array.from(doc.querySelectorAll(".pl-block.selected"));
  if (back?.doc !== doc) actor.outlineBack = {doc,x:win.scrollX,y:win.scrollY,selected,
                                             focus:doc.body.classList.contains("has-selection")};
  for (const b of selected) b.classList.remove("selected");
  node.classList.add("selected");
  doc.body.classList.add("has-selection");
  if (data.review) node.querySelectorAll("details.paper-warning").forEach(el => { el.open = true; });
  actor.interactions?.suppressScroll();
  node.scrollIntoView({block:"center",behavior:"instant"});
  return actor.source(node);
}
