"use strict";
(() => {
  const PL = PaperLoom;
  PL.ReaderFindBar = {
    create(state, shell, button, html, closeMenus) {
      const win = state.reader._window;
      const bar = html("div");
      bar.className = "paperloom-find-bar";
      bar.hidden = true;
      bar.setAttribute("role", "search");
      const input = html("input");
      input.type = "search"; input.maxLength = 256;
      input.placeholder = PL.t("在当前文本中查找");
      input.setAttribute("aria-label", input.placeholder);
      const counter = html("span");
      counter.setAttribute("role","status");
      const control = (symbol, label, callback) => {
        const el = html("button");
        el.type = "button"; el.textContent = symbol; el.title = label;
        el.setAttribute("aria-label",label);
        el.addEventListener("click",callback);
        return el;
      };
      const prev = control("↑",PL.t("上一处"),() => run(-1));
      const next = control("↓",PL.t("下一处"),() => run(1));
      bar.append(input,counter,prev,next,control("×",PL.t("关闭"),() => close()));
      shell.append(bar);
      button.title = PL.t("查找") + (Zotero.isMac ? " (⌘F)" : " (Ctrl+F)");
      button.setAttribute("aria-pressed","false");
      let sequence = 0, timer, view, browser;
      function status(index, count) {
        counter.textContent = count ? index + " / " + count : input.value.trim() ? PL.t("无匹配") : "";
        prev.disabled = next.disabled = !count;
      }
      async function run(step = 0) {
        win.clearTimeout(timer);
        const id = ++sequence;
        const frame = state.frame, global = frame?.browsingContext?.currentWindowGlobal;
        if (!global || global.documentURI?.scheme !== "file") return;
        const query = bar.hidden ? "" : input.value.trim();
        browser = frame;
        view = PL.ReaderPresentation.mode(state);
        try {
          const result = await PL.ReaderUI.readerActor(global).sendQuery("reader-find", {query, step, open:!bar.hidden});
          if (sequence === id && frame === state.frame && !bar.hidden) status(result.index, result.count);
        } catch (error) {
          if (sequence === id && frame === state.frame && !bar.hidden) {
            status(0, 0); counter.textContent = PL.t("阅读窗口已更新，请重试");
            Zotero.logError(error);
          }
        }
      }
      function open() {
        if (!state.saved || !state.frame || state.pane.hidden) return;
        closeMenus();
        const fresh = bar.hidden;
        bar.hidden = false;
        button.setAttribute("aria-pressed","true");
        input.focus({preventScroll:true}); input.select();
        if (fresh) { status(0,0); run(); }
      }
      function close(focus = true) {
        if (bar.hidden) return;
        bar.hidden = true;
        button.setAttribute("aria-pressed","false");
        run();
        if (focus) state.frame?.focus();
      }
      function shortcut(event) {
        if (event.isComposing || event.defaultPrevented || !state.saved || state.pane.hidden ||
            !state.pane.getClientRects().length) return;
        if (event.currentTarget === state.doc && state.mode !== "ocr") return;
        if (event.currentTarget === win && !state.pane.contains(event.target) &&
            !(state.mode === "ocr" && event.target === state.reader._iframe)) return;
        const find = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "f";
        if (!find && (bar.hidden || event.key !== "Escape")) return;
        event.preventDefault(); event.stopPropagation();
        if (find) open(); else close();
      }
      win.addEventListener("keydown",shortcut,true);
      state.doc.addEventListener("keydown",shortcut,true);
      input.addEventListener("input",event => {
        ++sequence;
        win.clearTimeout(timer);
        if (!event.isComposing) timer = win.setTimeout(() => run(),100);
      });
      input.addEventListener("keydown",event => {
        if (event.isComposing || event.key !== "Enter") return;
        event.preventDefault(); event.stopPropagation();
        run(event.shiftKey ? -1 : 1);
      });
      return {
        open, close,
        refresh() {
          if (!bar.hidden && (browser !== state.frame || view !== PL.ReaderPresentation.mode(state))) run();
        },
        destroy() {
          ++sequence;
          win.clearTimeout(timer);
          win.removeEventListener("keydown",shortcut,true);
          state.doc.removeEventListener("keydown",shortcut,true);
        },
      };
    },
  };
})();
