/* Self-contained saved-page controls. Native actions use a restricted Zotero actor. */
(() => {
  "use strict";
  const body = document.body;
  let sequence = 0;
  let active = true, mathObserver, layoutObserver, layoutFrame;
  const requests = new Map();
  document.addEventListener("PaperLoomActionResult", event => {
    let result;
    try { result = JSON.parse(event.detail); } catch (_) { return; }
    const pending = requests.get(result.id);
    if (pending) { requests.delete(result.id); clearTimeout(pending.timer); result.error ? pending.reject(new Error(result.error)) : pending.resolve(result.value); }
  });
  window.addEventListener("pagehide", () => {
    active = false;
    mathObserver?.disconnect();
    layoutObserver?.disconnect();
    if (layoutFrame) window.cancelAnimationFrame(layoutFrame);
    for (const pending of requests.values()) {
      clearTimeout(pending.timer);
      pending.reject(new Error("阅读页面已经关闭"));
    }
    requests.clear();
  });
  async function bridgeAvailable() {
    if (body.dataset.zoteroBridge === "true") return true;
    // The actor may load before its parent frame callbacks are installed. Ask
    // for a fresh handshake rather than permanently falling back after a race.
    document.dispatchEvent(new CustomEvent("PaperLoomReaderConnect", { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 100));
    const deadline = Date.now() + 5000;
    while (body.dataset.readerBridgeState && Date.now() < deadline) {
      if (body.dataset.zoteroBridge === "true") return true;
      if (body.dataset.readerBridgeState === "error") break;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    if (body.dataset.readerBridgeState) {
      throw new Error(body.dataset.readerBridgeError || "阅读器连接未完成，请重新打开当前 OCR／译文页面");
    }
    return false; // A saved page also remains usable in an ordinary browser.
  }
  async function action(data) {
    if (await bridgeAvailable()) {
      const id = ++sequence;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          requests.delete(id);
          reject(new Error("阅读器操作超时，请重新打开当前 OCR／译文页面后重试"));
        }, data.type === "save-ocr-edits" ? 120000 : 30000);
        requests.set(id, { resolve, reject, timer });
        document.dispatchEvent(new CustomEvent("PaperLoomAction", { bubbles: true, detail: JSON.stringify({ id, ...data }) }));
      });
    }
    if (data.type === "locate") throw new Error("请在 Zotero 的 OCR 阅读窗口中使用原文对照");
    if (data.type === "copy-latex" || data.type === "copy-code") {
      const area = document.createElement("textarea");
      area.style.cssText = "position:fixed;opacity:0;top:0;left:0";
      area.value = data.text; document.body.append(area);
      try {
        area.select();
        if (!document.execCommand("copy")) throw new Error("请选中内容后复制");
      } finally { area.remove(); }
    }
    if (data.type === "save-ocr-edits") throw new Error("请在 Zotero 的 OCR 阅读窗口中保存修改");
    if (data.type === "excel") {
      const blob = new Blob(["\ufeff" + PaperLoomExcel.buildWorkbook(data.items)], { type: "application/vnd.ms-excel;charset=utf-8" });
      const link = document.createElement("a"); link.href = URL.createObjectURL(blob); link.download = "paper-tables.xls";
      link.click(); setTimeout(() => URL.revokeObjectURL(link.href), 500);
    }
  }
  function button(parent, label, callback, name) {
    const node = document.createElement("button"); node.type = "button"; node.textContent = label; node.dataset.action = name;
    node.addEventListener("click", async event => {
      event.stopPropagation();
      try {
        await callback(); node.title = "已完成";
        if (name === "copy-latex" || name === "copy-code") { node.textContent = "已复制"; setTimeout(() => { node.textContent = label; }, 1200); }
      }
      catch (error) { document.getElementById("pl-status").textContent = error.message; }
    });
    parent.append(node); return node;
  }
  function select(section, navigate = true, revealPDF = false) {
    for (const selected of document.querySelectorAll(".pl-block.selected")) selected.classList.remove("selected");
    section.classList.add("selected"); body.classList.add("has-selection");
    if (navigate) return action({ type: "locate", revealPDF, block: section.dataset.blockId, page: Number(section.dataset.page), bbox: JSON.parse(section.dataset.bbox || "[]"), regions: JSON.parse(section.dataset.regions || "[]") });
  }
  for (const section of document.querySelectorAll(".pl-block")) {
    const tools = document.createElement("div"); tools.className = "pl-block-tools";
    if (Number(section.dataset.page) > 0) button(tools, `第 ${section.dataset.page} 页 · 对照 PDF`, () => select(section, true, true), "locate");
    section.prepend(tools);
    for (const program of section.querySelectorAll(".pl-program[data-code-source]")) {
      const header = program.querySelector(".pl-program-head");
      if (header && program.dataset.codeSource.trim() && !header.querySelector("button")) {
        button(header, section.dataset.blockType === "algorithm" ? "复制伪代码" : "复制代码",
          () => action({type:"copy-code", text:program.dataset.codeSource}), "copy-code");
      }
    }
    section.addEventListener("click", event => {
      if (event.target.closest("a,button,input,textarea,select,summary,.pl-edit-fields") || !window.getSelection().isCollapsed) return;
      select(section).catch(error => { document.getElementById("pl-status").textContent = error.message; });
    });
  }
  // Only large inline expressions become standalone scrollable rows. Preserve
  // the normal baseline of shorter notation and keep the copy control visible.
  function fitInlineMath() {
    if (!active || layoutFrame || !window.requestAnimationFrame) return;
    layoutFrame = window.requestAnimationFrame(() => {
      layoutFrame = null;
      if (!active) return;
      const changed = [], widths = new Map();
      for (const math of document.querySelectorAll(".math-inline[data-latex]")) {
        const glyphs = math.querySelector("mjx-math");
        const container = math.closest(".pl-program-body, .pl-target, .pl-source");
        if (!glyphs || !container || math.closest("td,th")) continue;
        if (!widths.has(container)) {
          const css = window.getComputedStyle(container);
          widths.set(container, container.clientWidth - (parseFloat(css.paddingLeft)||0) - (parseFloat(css.paddingRight)||0));
        }
        const width = widths.get(container);
        if (width <= 0) continue;
        const wide = glyphs.getBoundingClientRect().width > width - 2;
        if (wide !== math.classList.contains("pl-wide-math")) changed.push([math,wide]);
      }
      for (const [node,wide] of changed) node.classList.toggle("pl-wide-math",wide);
    });
  }
  function refreshMathControls() {
    if (!active) return;
    for (const math of document.querySelectorAll("[data-latex]")) {
      if (math.querySelector('button[data-action="copy-latex"]')) continue;
      button(math, "复制 LaTeX", async () => {
        await action({ type: "copy-latex", text: math.dataset.latex });
      }, "copy-latex").classList.add("pl-math-copy");
    }
  }
  // MathJax startup is asynchronous even when its script uses defer. A first
  // typeset can replace the formula's children after our controls were added.
  // Install immediately for plain HTML, then verify after that first typeset.
  refreshMathControls();
  body.dataset.mathControlsReady = "false";
  const mathControlsReady = Promise.resolve().then(() => window.MathJax?.startup?.promise)
    .catch(error => { body.dataset.mathControlsError = error.message || String(error); })
    .then(() => {
      if (!active) return;
      refreshMathControls();
      fitInlineMath();
      if (typeof ResizeObserver !== "undefined") {
        layoutObserver = new ResizeObserver(fitInlineMath);
        layoutObserver.observe(document.querySelector("main") || body);
      }
      document.fonts?.ready?.then(fitInlineMath);
      body.dataset.mathControlsReady = "true";
    });
  if (typeof MutationObserver !== "undefined") {
    let scheduled = false;
    const contains = (node, selector) => node.nodeType === 1 && (node.matches?.(selector) || node.querySelector?.(selector));
    mathObserver = new MutationObserver(records => {
      // Only react to new formula containers or removed copy controls, not to
      // every glyph MathJax emits (nor to our own button insertion).
      if (scheduled || !records.some(record =>
        Array.from(record.addedNodes).some(node => contains(node, "[data-latex]")) ||
        Array.from(record.removedNodes).some(node => contains(node, 'button[data-action="copy-latex"]')))) return;
      scheduled = true;
      Promise.resolve().then(() => { scheduled = false; refreshMathControls(); fitInlineMath(); });
    });
    mathObserver.observe(document.querySelector("main") || body, { childList: true, subtree: true });
  }
  const tables = Array.from(document.querySelectorAll(".pl-target table"));
  const items = () => tables.map((table, i) => ({ name: `表${i + 1}`, rows: PaperLoomExcel.tableRows(table) }));
  tables.forEach((table, i) => button(table.closest(".pl-block").querySelector(".pl-block-tools"), "导出 Excel", () => action({ type: "excel", items: [{ name: `表${i + 1}`, rows: PaperLoomExcel.tableRows(table) }] }), "export-table"));
  if (tables.length) button(document.querySelector("nav"), "导出全部表格", () => action({ type: "excel", items: items() }), "export-tables");
  for (const node of document.querySelectorAll("button[data-translation-mode]")) {
    node.addEventListener("click", () => {
      body.dataset.translationMode = node.dataset.translationMode;
      action({ type: "translation-mode", mode: node.dataset.translationMode }).catch(() => {});
    });
  }
  window.PaperLoomOffline = { select, action, refreshMathControls, mathControlsReady };
})();
