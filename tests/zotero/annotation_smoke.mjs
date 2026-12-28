export class PaperLoomAnnotationSmokeChild extends JSWindowActorChild {
  receiveMessage({name, data}) {
    const doc = this.document, win = this.contentWindow;
    if (name === "program-layout") {
      return (async () => {
        await win.wrappedJSObject.MathJax.startup.promise;
        const section = doc.querySelector('.pl-block[data-block-id="smoke-algorithm"]');
        if (!section) return {};
        const button = section.querySelector('button[data-action="copy-code"]');
        if (data?.copy) button?.click();
        return { selected:section.classList.contains("selected"), copy:!!button,
          lines:section.querySelectorAll(".pl-program-line").length, math:section.querySelectorAll("mjx-container").length,
          paired:!!section.querySelector(".pl-source"), source:section.querySelector(".pl-program")?.dataset.codeSource };
      })();
    }
    if (name === "find-shortcut") {
      doc.dispatchEvent(new win.KeyboardEvent("keydown", {key:"f",ctrlKey:true,bubbles:true,cancelable:true}));
      return true;
    }
    if (name === "find-text") {
      const ranges = win.wrappedJSObject.CSS.highlights.get("paperloom-find-current");
      return ranges ? [...ranges][0].toString() : "";
    }
    if (name === "formula-layout") {
      return (async () => {
        const view = win.wrappedJSObject, mathjax = view.MathJax;
        await mathjax.startup.promise;
        const sample = doc.createElement("div");
        sample.style.width = "380px";
        doc.querySelector("main").append(sample);
        for (const tex of ["\\frac{a}{b}", "x+".repeat(60) + "y"]) {
          const node = doc.createElement("div");
          node.className = "equation-wrap math-display notranslate";
          node.dataset.latex = tex; node.textContent = "\\[" + tex + "\\]";
          sample.append(node);
        }
        try {
          await mathjax.typesetPromise();
          view.PaperLoomOffline.refreshMathControls();
          await doc.fonts.ready;
          return Array.from(sample.children, node => {
            const eq = node.querySelector("mjx-container"), btn = node.querySelector(".pl-math-copy");
            const rect = node.getBoundingClientRect(), box = btn.getBoundingClientRect();
            return {outerX:node.scrollWidth-node.clientWidth, outerY:node.scrollHeight-node.clientHeight,
              innerX:eq.scrollWidth-eq.clientWidth, innerY:eq.scrollHeight-eq.clientHeight,
              visible:win.getComputedStyle(btn).opacity === "1" && box.top>=rect.top && box.bottom<=rect.bottom &&
                box.left>=rect.left && box.right<=rect.right+1 && box.width>0};
          });
        } finally { sample.remove(); }
      })();
    }
    if (name === "select" || name === "mark-point") {
      for (const node of doc.querySelectorAll(data.selector)) {
        const walker = doc.createTreeWalker(node, 4);
        let text;
        while ((text = walker.nextNode())) {
          const start = text.data.indexOf(data.words);
          if (start === -1) continue;
          text.parentElement.scrollIntoView({block: "center"});
          const range = doc.createRange();
          range.setStart(text, start);
          range.setEnd(text, start + data.words.length);
          win.getSelection().removeAllRanges();
          if (name === "mark-point") return range.getClientRects()[0]?.toJSON();
          win.getSelection().addRange(range);
          return true;
        }
      }
      throw new Error("Missing annotation fixture text: " + data.words);
    }
    if (name === "palette") {
      const tools = doc.querySelector(".pl-annotation-tools:not([hidden])");
      return {point: tools?.querySelector("button:not([disabled])")?.getBoundingClientRect().toJSON(),
        remove: [...(tools?.querySelectorAll("button") || [])].find(b => !b.hidden && b.textContent === "删除高亮与批注")?.getBoundingClientRect().toJSON(),
        status: tools?.querySelector('[role="status"]')?.textContent};
    }
    if (name === "has-highlight") return win.CSS.highlights.has("paperloom-annotation-" + data);
    return null;
  }
}
