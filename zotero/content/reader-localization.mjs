// Translate only the saved reader's controls. Its article and editor values
// can contain any language and must not be treated as interface strings.
const controls = [
  "body > nav", ".pl-block-tools", ".pl-math-copy", ".pl-editor-bar",
  ".pl-edit-fields", ".pl-inserted-heading", ".pl-deletion-note",
  "[data-paper-zoom]", "[data-paper-close]", ".paper-outline > summary", "body > details > summary",
  ".paper-view-badge", ".paper-image-dialog", ".paper-footnotes > h2",
  ".pl-program-head", ".pl-program-original > summary", ".paper-warning", ".pl-role",
].join(",");
const toolbarNodes = "a, button, select, option, label, textarea, input, span, strong, summary, h2";
const attributes = ["aria-label", "title", "placeholder"];

export function localizeReader(doc, strings) {
  if (!strings) return null;
  const text = key => Object.hasOwn(strings, key) ? strings[key] : key;
  function warning(note) {
    const prefix = "数字写法或数量有差异，请核对";
    if (!note.startsWith(prefix + "（") || text(prefix) === prefix) return text(note);
    const labels = note.slice(prefix.length + 1, -1).split("，")
      .map(item => item.replace(/^(原文|译文) /, (_, key) => text(key) + " ").replaceAll("、", ", "));
    return text(prefix) + " (" + labels.join(" / ") + ")";
  }
  const label = node => {
    for (const child of node.childNodes) {
      if (child.nodeType !== 3 || !child.data.trim()) continue;
      const key = child.data.trim();
      const match = /^第 (\d+) 页 · 对照 PDF$/.exec(key);
      const loc = match && node.dataset?.action === "locate";
      const editCount = node.closest(".pl-editor-bar") && /^(\d+) 个内容块修改，(\d+) 个移动，(\d+) 个新增标题$/.exec(key);
      let translated = text(key);
      if (node.matches("details.paper-warning")) translated = key.split("；").map(warning).join(" · ");
      if (loc) translated = text("第 {0} 页 · 对照 PDF").replace("{0}", match[1]);
      if (editCount) translated = text("{0} 个内容块修改，{1} 个移动，{2} 个新增标题")
        .replace(/\{([012])\}/g, (_, i) => editCount[Number(i) + 1]);
      if (translated !== key) child.data = child.data.replace(key, () => translated);
    }
    for (const name of attributes) {
      const key = node.getAttribute(name);
      if (key && text(key) !== key) node.setAttribute(name, text(key));
    }
  };
  const localize = node => {
    if (node.nodeType !== 1) return;
    if (node.matches(controls) || (node.matches(toolbarNodes) && node.closest(controls))) label(node);
    for (const area of node.querySelectorAll(controls)) {
      label(area);
      for (const control of area.querySelectorAll(toolbarNodes)) label(control);
    }
  };
  // Handle toolbars rebuilt after an edit or a new MathJax render.
  localize(doc.body);
  const observer = new doc.defaultView.MutationObserver(records => {
    for (const record of records) {
      if (record.target.nodeType === 1 && record.target.closest(controls)) label(record.target);
      for (const node of record.addedNodes) localize(node);
    }
  });
  observer.observe(doc.body, {childList: true, subtree: true});
  return observer;
}
