"use strict";
(() => {
  const PL = PaperLoom;
  const labels = {section:"章节",figure:"图片",table:"表格",algorithm:"伪代码",equation:"公式",term:"缩写",check:"待核对"};

  function rememberPDF(state) {
    if (state.mode !== "split") return null;
    const context = PL.PDFContext.current(state);
    const container = context.viewer?.container || context.doc?.getElementById("viewerContainer");
    if (!container) return null;
    return {context, container, top:container.scrollTop, left:container.scrollLeft,
      width:container.scrollWidth, height:container.scrollHeight, last:state.lastLocated};
  }

  async function restorePDF(state, position) {
    if (!position || state.mode !== "split") return;
    const frame = state.frame, request = state.locationRequest = Symbol("outline-back");
    await Promise.resolve(state.pdfNavigation).catch(() => {});
    const {context,container,top,left,width,height,last} = position;
    if (state.frame !== frame || state.locationRequest !== request || state.mode !== "split"
        || !PL.PDFContext.same(state,context) || !container.isConnected) return;
    PL.ScrollSync.mutePDF(state);
    PL.Comparison.clear(state);
    container.scrollTop = height ? top * container.scrollHeight / height : top;
    container.scrollLeft = width ? left * container.scrollWidth / width : left;
    state.lastLocated = last;
    if (last?.page) await PL.ReaderUI.locate(state,last,false);
  }

  PL.ReaderNavigation = {
    create(state, panel, button, html, closeMenus) {
      const win = state.reader._window;
      panel.classList.add("paperloom-navigation");
      const controls = html("div"), input = html("input"), back = html("button");
      const filters = html("div"), list = html("div"), status = html("span");
      input.type = "search"; input.maxLength = 200;
      input.placeholder = PL.t("筛选章节、图表、公式或伪代码");
      input.setAttribute("aria-label", input.placeholder);
      back.type = "button"; back.textContent = PL.t("返回阅读位置"); back.hidden = true;
      status.setAttribute("role","status");
      controls.className = "pl-nav-head"; filters.className = "pl-nav-filters"; list.className = "pl-nav-list";
      controls.append(input,back); panel.append(controls,filters,status,list);
      let current = "", rows = [], frame = null, serial = 0, actor = null, pdfBack = null;
      const normalize = text => String(text||"").normalize("NFKC").replace(/\s+/g," ").toLowerCase();
      async function jump(row) {
        if (!actor || !frame || state.frame !== frame) return;
        const active = frame, query = row ? {id:row.id,review:current === "check" || row.kind==="check"} : {back:true};
        const source = await actor.sendQuery("outline-jump",query);
        if (state.frame !== active) return;
        if (!source) { status.textContent=PL.t("阅读窗口已更新，请重试"); return; }
        back.hidden = !row;
        closeMenus(true);
        if (!row) {
          const position = pdfBack;
          pdfBack = null;
          await restorePDF(state,position);
        }
        else if (state.mode === "split" && source.page > 0) {
          pdfBack ||= rememberPDF(state);
          await PL.ReaderUI.locate(state,source);
        }
      }
      function render() {
        list.replaceChildren();
        for (const child of filters.children) child.setAttribute("aria-pressed",String(child.dataset.filter === current));
        const query = normalize(input.value.trim()), matches = rows.filter(row =>
          (!current || (current==="check" ? row.review : row.kind === current)) &&
          (!query || row.normalized.includes(query)));
        status.textContent = matches.length ? matches.length + " / " + rows.length : PL.t("无匹配");
        for (const row of matches) {
          const item = html("button"), tag = html("span"), detail = html("span");
          item.type = "button"; item.className = "pl-nav-item"; item.dataset.blockId = row.id;
          tag.textContent = PL.t(labels[row.kind]) + (row.page > 0 ? " · " + row.page : "");
          detail.textContent = row.text || row.source || row.note || PL.t(labels[row.kind]);
          detail.dir = "auto"; item.append(tag,detail);
          if (row.kind === "term" && row.source) {
            const context = html("small"); context.textContent = row.source; context.dir = "auto"; item.append(context);
          }
          if (row.note && (current==="check" || row.kind === "check")) {
            const note = html("small"); note.textContent = row.note; item.append(note);
          }
          item.title = [row.text,row.source,row.note].filter(Boolean).join("\n");
          item.addEventListener("click",PL.run(win,() => jump(row)));
          list.append(item);
        }
        list.scrollTop = 0;
      }
      async function load() {
        if (panel.hidden) return;
        const active = state.frame;
        if (!active || !state.saved) return;
        if (frame !== active) { current = ""; input.value = ""; back.hidden = true; pdfBack = null; }
        const sequence = ++serial;
        frame = active; actor = null; rows = [];
        filters.replaceChildren(); list.replaceChildren();
        status.textContent = "…"; input.focus({preventScroll:true});
        try {
          const session = PL.ReaderUI.readerActor(active.browsingContext.currentWindowGlobal);
          const found = await session.sendQuery("paper-outline",{});
          if (active !== state.frame || sequence !== serial || panel.hidden) return;
          if (!Array.isArray(found)) throw new Error(PL.t("阅读窗口已更新，请重试"));
          actor = session;
          rows = found.filter(r => Object.hasOwn(labels,r.kind)).map(r=>({...r,
            normalized:normalize([r.text,r.source,r.note,PL.t(labels[r.kind]),r.page].join(" "))}));
          let keep = false;
          for (const [key,name] of Object.entries({"":"全部",...labels})) {
            const count = rows.filter(r => !key || (key==="check" ? r.review : key===r.kind)).length;
            if (!count && key) continue;
            const choice = html("button"); choice.type="button"; choice.dataset.filter=key;
            choice.textContent = PL.t(name) + " " + count;
            choice.addEventListener("click",()=>{ current=key; render(); });
            filters.append(choice);
            keep ||= current === key;
          }
          if (!keep) current="";
          render();
        } catch (error) {
          if (active === state.frame && sequence === serial) status.textContent=PL.t("阅读窗口已更新，请重试");
        }
      }
      button.addEventListener("click",load);
      input.addEventListener("input",render);
      back.addEventListener("click",PL.run(win,() => jump(null)));
      panel.addEventListener("keydown",event => {
        if (event.isComposing) return;
        const el = event.target;
        if (el === input && event.key === "Enter") {event.preventDefault(); list.firstElementChild?.click(); return;}
        if (!["ArrowUp","ArrowDown"].includes(event.key) || (el !== input && el.parentElement !== list)) return;
        event.preventDefault();
        const next = el === input ? list.firstElementChild : event.key === "ArrowDown" ?
          el.nextElementSibling || el : el.previousElementSibling || input;
        next?.focus();
      });
      return { reset() {
        ++serial; frame = actor = pdfBack = null; rows = []; input.value = ""; back.hidden = true;
        list.replaceChildren(); filters.replaceChildren();
        if (!panel.hidden) closeMenus();
      }};
    },
  };
})();
